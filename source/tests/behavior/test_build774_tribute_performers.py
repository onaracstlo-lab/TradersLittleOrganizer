from types import SimpleNamespace

import pytest
from tests.event_fixture import fixture_vocabulary

from tlo_event_detector import tribute_context
from tlo_models import Candidate, ShowMetadata
from tlo_phase23_v2 import _apply_setlist_metadata_to_noncompliant_record, _apply_resolved_event
from tests.behavior.test_build771_copy_delete_identity import _matcher

pytestmark = pytest.mark.behavior


@pytest.mark.parametrize("header,honoree,performer,event,venue,city,region,day", [
    ("Tapestry: Tribute to Carole King\nMystic Lake Casino\nPrior Lake, MN\nJan. 20th, 2023", "Carole King", "Tapestry", "Tribute to Carole King", "Mystic Lake Casino", "Prior Lake", "MN", "2023-01-20"),
    ("A Tribute To The Beatles White Album\nRidgefield Playhouse\nRidgefield, CT\nOctober 8, 2019\nMicky Dolenz - vocals\nTodd Rundgren - vocals, guitar", "Beatles", "Various Artists", "A Tribute To The Beatles White Album", "Ridgefield Playhouse", "Ridgefield", "CT", "2019-10-08"),
    ("Tribute to Tony Rice featuring The LowCo Grass Co.\nThe Pour House Deck\nJames Island, SC\nMarch 4, 2021 [Thursday]", "Tony Rice", "The LowCo Grass Co.", "Tribute to Tony Rice", "The Pour House Deck", "James Island", "SC", "2021-03-04"),
])
def test_honoree_is_not_the_artist(tmp_path, header, honoree, performer, event, venue, city, region, day):
    p=tmp_path/"info.txt"
    p.write_text(header+"\n\nSource: Audience recording\n01 Song\n02 Song",encoding="utf-8")
    context=tribute_context(str(p))
    assert context.performer==performer and context.event==event
    r=ShowMetadata(1,"Tributes "+day,str(tmp_path),str(p),1,artist=honoree,date=day)
    evidence={"artist":[Candidate(honoree,"path pattern:"+honoree,70)]}
    config=SimpleNamespace(tlo_dbs_dir="",compliant=False,add_identified_events=True,event_vocabulary=fixture_vocabulary())
    _apply_setlist_metadata_to_noncompliant_record(config,r,evidence,[],_matcher(honoree))
    assert r.artist==performer
    assert r.venue==venue and r.city==city and r.region==region
    r.evidence=evidence
    r.show_name=f"{r.artist} {day} {r.venue} {r.location}"
    _apply_resolved_event(r,config)
    assert r.event==event


def test_tribute_only_does_not_invent_artist(tmp_path):
    p=tmp_path/"info.txt";p.write_text("Tribute to Miles Davis\nMusic Hall\nBoston, MA\n1992-01-02\n01 Song\n02 Song",encoding="utf-8")
    assert tribute_context(str(p)).performer==""
    r=ShowMetadata(1,"Tributes",str(tmp_path),str(p),2,artist="Miles Davis",date="1992-01-02")
    _apply_setlist_metadata_to_noncompliant_record(SimpleNamespace(tlo_dbs_dir="",compliant=False),r,{"artist":[Candidate("Miles Davis","path pattern",70)]},[],_matcher("Miles Davis"))
    assert not r.artist


def test_not_tour_or_track_context(tmp_path):
    p=tmp_path/"info.txt";p.write_text("Artist\n01 Song\nTribute to Miles Davis\nSome name - guitar\nOther name - bass",encoding="utf-8")
    assert tribute_context(str(p)) is None
