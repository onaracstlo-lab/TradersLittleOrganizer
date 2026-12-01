"""Build 768 targeted regression coverage for the Build 765 deep review."""
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.behavior.test_build763_relationships import BASE, TRACKS, SECOND, record, titles_from_fixture
from tlo_relationships import classify_recordings, _kind_hints, physical_key
from tlo_relationship_aggregation import plan_relationship_aggregations, preflight_aggregation_corruption, apply_relationship_aggregations
from tlo_relationship_reverse import master_history_paths, load_master_history, guard_master_directory_move
from tlo_reverse_folders import prepare_reverse_plan, reverse_folder_operations, ReverseFoldersError
from tlo_sibling_collections import _execute_plan

pytestmark = pytest.mark.behavior


def parts(root):
    a = record(root, BASE+" (Set 1)", TRACKS)
    b = record(root, BASE+" (Set 2)", SECOND)
    classify_recordings([a,b], title_reader=titles_from_fixture)
    return a,b


def commit(root, home):
    a,b = parts(root)
    plan,_ = plan_relationship_aggregations([a,b],[{},{}],search_root=str(root))[0]
    log=home/"complete.log"
    log.touch()
    _execute_plan(plan,str(log),tlo_home=str(home))
    return a,b,Path(plan.final_path)


def test_corruption_blocks_entire_master_before_move(tmp_path, monkeypatch):
    from tlo_corruption import CorruptionAssessment, CorruptionOutcome
    a,b=parts(tmp_path)
    groups=[{},{}]
    seen=[]
    def corruption(config, group, record, **kwargs):
        seen.append(record.main_dir_path)
        return CorruptionOutcome(CorruptionAssessment(
            corrupt_files=[record.main_dir_path] if record is b else []))
    monkeypatch.setattr("tlo_corruption.handle_group_corruption",corruption)
    config=SimpleNamespace(current_search_path=str(tmp_path))
    prepared=[(a,[],[]),(b,[],[])]
    blocked=preflight_aggregation_corruption(config,prepared,groups,set(),
                enabled=True,check_tag_write=True,deep_audio_check=True)
    assert seen==[a.main_dir_path,b.main_dir_path]
    assert blocked=={1}
    assert all("_relationship_corruption_outcome" in g for g in groups)
    assert apply_relationship_aggregations(config,prepared,groups,blocked)==[]
    assert Path(a.main_dir_path).is_dir() and Path(b.main_dir_path).is_dir()


def test_symlink_ancestor_master_reversible(tmp_path):
    disk=tmp_path/"disk"; disk.mkdir()
    actual=disk/"music"; actual.mkdir()
    link=tmp_path/"library"
    try:
        link.symlink_to(disk,target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable")
    home=tmp_path/"home"; home.mkdir()
    a,b,master=commit(link/"music",home)
    history=load_master_history(str(home),master_history_paths(str(home))[0])
    assert history["parent_real"]==physical_key(str(actual))
    assert reverse_folder_operations(prepare_reverse_plan(str(master),tlo_home=str(home))).reversed==1
    assert Path(a.main_dir_path).is_dir() and Path(b.main_dir_path).is_dir()


def test_spent_master_does_not_shadow_ordinary_reverse(tmp_path):
    music=tmp_path/"music"; music.mkdir()
    home=tmp_path/"home"; home.mkdir()
    a,b,master=commit(music,home)
    (home/"logs"/"tags_P1.txt").write_text(
        f"RENAME_COMPLIANTLY: {music/'prior-name'} -> {a.main_dir_path}\n",encoding="utf-8")
    assert reverse_folder_operations(prepare_reverse_plan(str(master),tlo_home=str(home))).reversed==1
    plan=prepare_reverse_plan(a.main_dir_path,tlo_home=str(home))
    assert plan.operations[0].operation=="rename"
    assert reverse_folder_operations(plan).reversed==1
    history=load_master_history(str(home),master_history_paths(str(home))[0])
    assert history["restored"] is True
    assert Path(b.main_dir_path).is_dir()


def test_broad_mixed_reverse_refuses_to_hide_ordinary(tmp_path):
    music=tmp_path/"music"; music.mkdir()
    home=tmp_path/"home"; home.mkdir()
    _,_,master=commit(music,home)
    other=music/"another"; other.mkdir()
    (home/"logs"/"tags_P1.txt").write_text(
        f"RENAME_COMPLIANTLY: {music/'previous'} -> {other}\n",encoding="utf-8")
    with pytest.raises(ReverseFoldersError,match="Both relationship masters"):
        prepare_reverse_plan(str(music),tlo_home=str(home))
    assert prepare_reverse_plan(str(master),tlo_home=str(home)).operations[0].operation=="relationship-master"


def test_master_members_protected_until_reverse(tmp_path):
    music=tmp_path/"music"; music.mkdir()
    home=tmp_path/"home"; home.mkdir()
    a,b,master=commit(music,home)
    child=next(master.iterdir())
    with pytest.raises(OSError,match="Reverse the master"):
        guard_master_directory_move(str(home),str(child))
    reverse_folder_operations(prepare_reverse_plan(str(master),tlo_home=str(home)))
    guard_master_directory_move(str(home),a.main_dir_path)


def test_retagged_historical_copy_not_alternate(tmp_path):
    a=record(tmp_path,BASE,[(n,c+b"tag") for n,c in TRACKS])
    b=record(tmp_path,BASE+" (copy1)",TRACKS)
    classify_recordings([a,b],title_reader=titles_from_fixture)
    assert b.relationship_kind=="uncertain"
    assert not b.relationship_suffix.startswith("(alt")


def test_venue_timing_and_part_words_not_hints(tmp_path):
    base="Artist 2002-05-06 The Evening Muse City ST"
    a=record(tmp_path,base+" (early)",TRACKS,venue="The Evening Muse",notes="(early)")
    b=record(tmp_path,base+" (late)",SECOND,venue="The Evening Muse",notes="(late)")
    classify_recordings([a,b],title_reader=titles_from_fixture)
    assert [a.relationship_suffix,b.relationship_suffix]==["(p01)","(p02)"]
    c=record(tmp_path,"Artist 2002-05-06 Side A Club City ST",TRACKS,venue="Side A Club")
    assert _kind_hints(c)==("",0)


def test_unsupported_atomic_rename_keeps_both_paths(tmp_path,monkeypatch):
    import ctypes
    import tlo_folder_rename as rename
    import sys
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux renameat2 test")
    source=tmp_path/"source"; source.mkdir()
    dest=tmp_path/"dest"; dest.mkdir()
    class Reject:
        def __call__(self,*args):
            ctypes.set_errno(errno.EINVAL)
            return -1
    monkeypatch.setattr(rename.ctypes,"CDLL",lambda *a,**k:SimpleNamespace(renameat2=Reject()))
    with pytest.raises(OSError,match="no-overwrite"):
        rename._rename_noreplace(str(source),str(dest))
    assert source.is_dir() and dest.is_dir()


def test_online_preflight_replay_preserves_results_and_failures():
    from tlo_phase23_v2 import _relationship_online_lookup
    config=SimpleNamespace(relationship_lookup_cache={})
    calls=[]
    def lookup(*a,**kw):
        calls.append(a)
        if a==("error",):
            raise OSError("timeout")
        return [{"venue":"Hall"}]
    result=_relationship_online_lookup(config,"etree",lookup,"Artist")
    result[0]["venue"]="changed"
    assert _relationship_online_lookup(config,"etree",lookup,"Artist")==[{"venue":"Hall"}]
    for _ in range(2):
        with pytest.raises(RuntimeError,match="timeout"):
            _relationship_online_lookup(config,"etree",lookup,"error")
    assert calls==[("Artist",),("error",)]


def test_unique_sidecar_temps_do_not_follow_fixed_symlinks(tmp_path):
    from tlo_postprocess import _write_bootlist_csv
    sentinel=tmp_path/"sentinel"; sentinel.write_text("unchanged",encoding="utf-8")
    try:
        (tmp_path/"setlist-index.json.tmp").symlink_to(sentinel)
        (tmp_path/"recording-relationships.json.tmp").symlink_to(sentinel)
    except OSError:
        pytest.skip("symbolic links unavailable")
    _write_bootlist_csv(str(tmp_path),[{"Show":BASE,"VolumePath":"[Disk] /path","Setlist":"one.txt"}])
    assert sentinel.read_text(encoding="utf-8")=="unchanged"


def test_flac_growth_publishes_complete_file(tmp_path):
    import shutil
    import subprocess
    import wave
    from mutagen.flac import FLAC
    from tlo_atomic_audio import save_audio_tags
    encoder=shutil.which("flac")
    ffmpeg=shutil.which("ffmpeg")
    if not encoder and not ffmpeg:
        pytest.skip("native FLAC and FFmpeg encoders unavailable")
    wav=tmp_path/"test.wav"
    with wave.open(str(wav),"wb") as stream:
        stream.setnchannels(1); stream.setsampwidth(2); stream.setframerate(44100)
        stream.writeframes(b"\0\0"*4410)
    path=tmp_path/"test.flac"
    if encoder:
        subprocess.run([encoder,"-s","--no-padding","-o",str(path),str(wav)],check=True)
    else:
        subprocess.run([ffmpeg,"-v","error","-i",str(wav),str(path)],check=True)
    audio=FLAC(path); signature=audio.info.md5_signature
    audio["title"]="x"*32768
    save_audio_tags(audio,str(path))
    after=FLAC(path)
    assert after["title"]==["x"*32768] and after.info.md5_signature==signature
    if encoder:
        subprocess.run([encoder,"-s","-t",str(path)],check=True)
    else:
        subprocess.run([ffmpeg,"-v","error","-i",str(path),"-f","null","-"],check=True)
    assert not list(tmp_path.glob(".tlo-tag-growth-*"))


def test_old_restored_history_retired_before_ordinary_move(tmp_path):
    import json
    music=tmp_path/"music"; music.mkdir()
    home=tmp_path/"home"; home.mkdir()
    a,_,master=commit(music,home)
    plan=prepare_reverse_plan(str(master),tlo_home=str(home))
    assert reverse_folder_operations(plan).reversed==1
    history=Path(master_history_paths(str(home))[0])
    data=json.loads(history.read_text(encoding="utf-8"))
    data.pop("restored")
    history.write_text(json.dumps(data),encoding="utf-8")
    guard_master_directory_move(str(home),a.main_dir_path)
    assert load_master_history(str(home),str(history))["restored"] is True


def test_shared_worker_cancel_state():
    import threading
    from tlo_runtime_control import (initialize_inventory_worker, request_cancel,
        is_cancel_requested, clear_cancel_request, clear_pause,
        register_active_cancel_proxy, unregister_active_pause_proxy)
    pause=threading.Event()
    cancel=threading.Event()
    try:
        initialize_inventory_worker("fast",pause,cancel)
        assert not is_cancel_requested()
        cancel.set()
        assert is_cancel_requested()
        cancel.clear()
        request_cancel()
        assert cancel.is_set()
    finally:
        clear_cancel_request()
        clear_pause()
        register_active_cancel_proxy(None)
        unregister_active_pause_proxy(pause)
