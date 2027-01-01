"""Recovery errors guide real filing inputs without relaxing identity or clocks."""
import pytest
from src.projects.thesis_case import write


def test_disclosure_references_show_only_the_selected_projects_legal_revisions(store, project):
    idea = store.create_idea(project.project_id, kind='hypothesis', title='one issuer',
                             instruments=['AAPL.US'], source='user', universe='US')
    source = dict(subject='AAPL.US', section='Item 1A', method='authorized original',
                  excerpt='Revenue changed.', url='https://issuer.example/filing', complete=False,
                  available_at='2025-05-01T20:00:00Z', retrieved_at='2026-09-08T12:00:00Z')
    good = write(store, idea, dict(schema='filing-section/v1', input=source), 'user')
    with pytest.raises(ValueError, match='actual saved.*not source labels') as error:
        write(store, idea, dict(schema='disclosure-comparison/v1',
              input=dict(as_of='2026-09-08T12:01:00Z', revisions=['annual-report-2024'])), 'user')
    assert good['revision'] in str(error.value)
    healthy = write(store, idea, dict(schema='disclosure-comparison/v1',
                    input=dict(as_of='2026-09-08T12:01:00Z', revisions=[good['revision']])), 'user')
    assert healthy['document']['comparison']['gaps'] == []
    with pytest.raises(ValueError, match='qualified instrument.*AAPL.US'):
        write(store, idea, dict(schema='filing-section/v1', input=dict(source, subject='Apple Annual Report')), 'user')
    with pytest.raises(ValueError, match='printed source date is not an instant'):
        write(store, idea, dict(schema='filing-section/v1', input=dict(source, available_at='2025-05-01')), 'user')
