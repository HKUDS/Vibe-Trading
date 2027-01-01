"""Date-only local materials remain usable without inventing public instants."""
from datetime import datetime
import pytest

from src.projects.thesis_case import write
from src.projects.materials import passages


def test_date_only_material_preserves_visibility_and_repeat_identity(store, project):
    idea = store.create_idea(project.project_id, kind='hypothesis', title='dated material',
                             instruments=['MSFT.US'], source='user', universe='US')
    data = dict(instrument='MSFT.US', period_end='2025-03-31',
                due='2026-09-08T12:00:00Z', required=['call', 'filing'],
                local=[dict(kind='call', source='local authorized transcript', version='final',
                            published='2025-04-30', received='2026-09-08T12:01:00Z',
                            excerpt='Demand increased.', partial=True)])
    result = write(store, idea, dict(schema='quarter-material/v1', input=data), 'user')
    doc = result['document']
    row = doc['result']['rows'][0]
    assert row['published'] is None and row['published_date'] == '2025-04-30'
    assert row['received'] == '2026-09-08T12:01:00Z'
    assert row['clock'] == 'received' and row['time_issue'] == 'unknown_publication_time'
    assert row['partial'] and row['late'] and row['versions'] == 1
    assert doc['input']['local'][0]['published'] is None
    assert doc['result']['status'] == 'incomplete'
    assert list(passages('quarter-material/v1', doc, doc['input'],
                         datetime.fromisoformat('2026-09-08T12:00:59+00:00'))) == []
    evidence = list(passages('quarter-material/v1', doc, doc['input'],
                            datetime.fromisoformat('2026-09-08T12:02:00+00:00')))
    assert len(evidence) == 1 and evidence[0]['published'] is None
    assert evidence[0]['time_issue'] == ['unknown_publication_time']
    repeated = write(store, idea, dict(schema='quarter-material/v1',
                     input=dict(data, previous=result['revision'])), 'user')
    assert repeated['revision'] == result['revision'] and repeated['created'] is False
    assert len(repeated['document']['result']['materials']) == 1
    changed = dict(data, previous=result['revision'])
    changed['local'] = [dict(data['local'][0], published_date='2025-05-01')]
    with pytest.raises(ValueError, match='conflicting material publication date precision'):
        write(store, idea, dict(schema='quarter-material/v1', input=changed), 'user')


def test_material_versions_use_one_clock_for_unknown_publication(store, project):
    idea = store.create_idea(project.project_id, kind='hypothesis', title='clock alignment',
                             instruments=['MSFT.US'], source='user', universe='US')
    common = dict(kind='call', source='local authorized transcript', partial=False)
    data = dict(instrument='MSFT.US', period_end='2025-03-31', due='2026-09-08T12:00:00Z',
                required=['call'], local=[
        dict(common, version='known', published='2025-05-01T12:00:00Z',
             received='2026-09-08T12:01:00Z', excerpt='Known publication.'),
        dict(common, version='later-receipt', published=None, published_date='2025-04-30',
             received='2026-09-08T12:02:00Z', excerpt='Date-only later receipt.')])
    doc = write(store, idea, dict(schema='quarter-material/v1', input=data), 'user')['document']
    assert doc['result']['rows'][0]['version'] == 'later-receipt'
    assert doc['result']['rows'][0]['clock'] == 'received'
    evidence = list(passages('quarter-material/v1', doc, doc['input'],
                            datetime.fromisoformat('2026-09-08T12:03:00+00:00')))
    assert [p['quote'] for p in evidence] == ['Date-only later receipt.']
    assert evidence[0]['published'] is None
    broken = dict(data, local=[dict(common, version='future', published_date='2027-01-01',
                                 published=None, received='2026-09-08T12:00:00Z', excerpt='Bad date.')])
    with pytest.raises(ValueError, match='publication and receipt times'):
        write(store, idea, dict(schema='quarter-material/v1', input=broken), 'user')


def test_local_calendar_date_is_not_assumed_to_be_utc(store, project):
    idea = store.create_idea(project.project_id, kind='hypothesis', title='local-date original',
                             instruments=['MSFT.US'], source='user', universe='US')
    data = dict(instrument='MSFT.US', period_end='2025-03-31', due='2026-09-08T12:00:00Z',
                required=['call'], local=[dict(kind='call', source='authorized dated original', version='one',
                    published=None, published_date='2026-09-09', received='2026-09-08T18:30:00Z',
                    excerpt='Local dates have an unknown timezone.')])
    row = write(store, idea, dict(schema='quarter-material/v1', input=data), 'user')['document']['result']['rows'][0]
    assert row['published'] is None and row['published_date'] == '2026-09-09'
    assert row['clock'] == 'received' and row['time_issue'] == 'unknown_publication_time'


def test_large_quarter_reply_preserves_idempotent_receipt_without_repeating_excerpts():
    import json
    from src.tools.research_fields import revision_summary

    article = {"kind": "release", "version": "v1", "excerpt": "x" * 8200}
    row = dict(schema="quarter-material/v1", revision="note_a_r1", idea_id="idea_a", created=False,
               document={"input": {"local": [article], "previous": "note_a_r1"},
                         "result": {"status": "complete", "materials": [article], "rows": [
                             {"kind": "release", "version": "v1", "partial": True, "late": True}]}})
    view = revision_summary(row)
    assert len(json.dumps(view)) < 1200 and view["created"] is False
    assert view["full_read"]["query"] == "full:note_a_r1"
    assert view["document"]["result"]["rows"] == row["document"]["result"]["rows"]
    assert row["document"]["result"]["materials"][0]["excerpt"] == "x" * 8200
