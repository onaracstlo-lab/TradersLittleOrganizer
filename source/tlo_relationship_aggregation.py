"""Physical aggregation of positively established, independent recording parts.

Uses the existing registered sibling-collection transaction and its recovery.
The master is a container, not an extra inventory recording. Children retain
their individual metadata and setlists. No action is planned for non-siblings,
ambiguous members, symlinks, incomplete manifests or existing unrelated targets.
"""
from __future__ import annotations

import os
from collections import defaultdict

from tlo_relationships import flac_manifest, same_physical_folder, _within
from tlo_rename_safety import safe_rename_target, safe_compliant_folder_name
from tlo_sibling_collections import CollectionMember, CollectionPlan, _execute_plan
from tlo_version import VERSION as _TLO_CANONICAL_VERSION

__version__ = _TLO_CANONICAL_VERSION


def plan_relationship_aggregations(records, groups, *, search_root, conflicts=()):
    grouped = defaultdict(list)
    blocked = set(conflicts)
    for index, (record, group) in enumerate(zip(records, groups)):
        if record.relationship_part and record.relationship_kind in ("part", "alternate", "copy") and not record.show_in_conflict:
            grouped[(record.relationship_family, record.relationship_base)].append((index, record, group))
    plans = []
    for (_family, base), members in grouped.items():
        if len(members) < 2 or not base or any(i in blocked for i, _, _ in members):
            continue
        members.sort(key=lambda row: (row[1].relationship_part, row[1].relationship_kind != "part", row[1].show_name.casefold()))
        primary_parts = [record.relationship_part for _, record, _ in members if record.relationship_kind == "part"]
        if len(primary_parts) < 2 or primary_parts != list(range(1, len(primary_parts) + 1)) or any(
                record.relationship_part not in primary_parts for _, record, _ in members):
            continue
        paths = [os.path.abspath(record.main_dir_path) for _, record, _ in members]
        parent = os.path.dirname(paths[0])
        if any(os.path.dirname(path) != parent or same_physical_folder(path, search_root) for path in paths):
            continue
        if os.path.islink(parent) or any(flac_manifest(path) is None for path in paths):
            continue
        if any(other.main_dir_path and os.path.abspath(other.main_dir_path) not in paths
               and any(_within(other.main_dir_path, path)
                       for path in paths)
               for other in records):
            continue
        # Never move a source directory which also serves as another group's ancestor.
        if any(len(os.fsencode(path)) > 220 for path in paths):
            continue
        try:
            if any(os.stat(path).st_dev != os.stat(parent).st_dev for path in paths):
                continue
        except OSError:
            continue
        master = safe_compliant_folder_name(base)
        final = os.path.join(parent, master)
        # Already in their master; don't nest or flatten on repeated scans.
        if os.path.normcase(parent) == os.path.normcase(os.path.join(os.path.dirname(parent), master)):
            continue
        if os.path.lexists(final) and not any(same_physical_folder(final, path) for path in paths):
            continue
        children = []
        for (_, record, _), path in zip(members, paths):
            target = safe_compliant_folder_name(record.show_name)
            accepted, _reason = safe_rename_target(os.path.basename(path), target,
                artist=record.artist, date=record.date,
                verified_prefix=record.verified_rename_prefix,
                relationship_reclassification=True)
            if not accepted or len(os.fsencode(os.path.join(final, accepted))) > 240:
                break
            children.append(CollectionMember(path, record.relationship_part, target_name=accepted))
        if len(children) != len(members) or len({m.target_name.casefold() for m in children}) != len(children):
            continue
        plans.append((CollectionPlan(parent, master, "relationship_parts", children), members))
    return plans


def preflight_aggregation_corruption(config, prepared, groups, conflicts, *, enabled, check_tag_write, deep_audio_check):
    """Assess candidate members in original locations; cache the applied outcome.
    
    A single unsafe member prevents the entire family move. Normal per-group
    processing consumes these outcomes rather than probing or trashing twice.
    """
    from tlo_corruption import handle_group_corruption
    from tlo_options import defensive_corruption_policy_values
    from tlo_runtime_control import throttle_point
    blocked = set(conflicts)
    plans = plan_relationship_aggregations([item[0] for item in prepared], groups,
                                           search_root=config.current_search_path, conflicts=blocked)
    if not enabled:
        return blocked
    files, folders, threshold = defensive_corruption_policy_values(config)
    for _plan, members in plans:
        for index, record, group in members:
            throttle_point(config)
            outcome = handle_group_corruption(config, group, record,
                corrupt_files=files, corrupt_folders=folders, folder_threshold=threshold,
                check_tag_write=check_tag_write, deep_audio_check=deep_audio_check)
            group["_relationship_corruption_outcome"] = outcome
            if (outcome.show_removed or outcome.unverifiable or outcome.whole_folder_trash_failed
                    or outcome.unexpected_error or outcome.assessment.corrupt_files):
                blocked.add(index)
    return blocked


def apply_relationship_aggregations(config, prepared, groups, conflicts):
    """Commit all safe sibling plans, then rewrite each exact catalog path."""
    from tlo_tag_lib import _rewrite_group_paths, _rewrite_record_paths
    plans = plan_relationship_aggregations([item[0] for item in prepared], groups,
                                         search_root=config.current_search_path, conflicts=conflicts)
    moved = []
    for plan, members in plans:
        # The transaction validates current ownership and rolls back incomplete
        # moves. Propagate failure instead of continuing with stale paths.
        _execute_plan(plan, config.logs.paths.complete_paths, tlo_home=config.TLOHome)
        for member, (_, record, group) in zip(plan.members, members):
            destination = os.path.join(plan.final_path, member.target_name)
            _rewrite_group_paths(group, member.path, destination, mutate=True)
            _rewrite_record_paths(record, member.path, destination, mutate=True)
            moved.append(group)
            config.logs.tag("RELATIONSHIP_PART_MOVE: %s -> %s", member.path, destination)
        config.logs.tag("RELATIONSHIP_MASTER_CREATED: %s | parts=%s", plan.final_path, len(members))
    return moved
