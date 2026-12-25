"""The institution being studied and a requester's affiliation play different roles."""
import json
from datetime import date

import pytest

from app.discovery_handoff import anchor_plan
from app.graph.compiler import _synthesis_question
from app.graph.state import DAGDefinition, PlanNode
from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query
from app.research_limits import recommend_limits


def preview(question, *, context=None, **options):
    return interpret_query(
        question, QueryOptions(**options), DeliveryRequest(), owner_id='reader',
        organization=None, skill_context={}, request_limits={}, context=context,
        reference=date(2026, 12, 12),
    )


@pytest.mark.parametrize('question, university', [
    ('东南大学的推理优化模型的研究', '东南大学'),
    ('请帮我调研东南大学在推理优化模型方面的研究', '东南大学'),
    ('我是东南大学的学生，请调研南京大学的推理优化模型', '南京大学'),
    ('我在浙江大学读研，想了解东南大学的推理优化模型', '东南大学'),
])
def test_subject_and_topic_reach_the_plan_as_separate_inputs(question, university):
    result = preview(question)
    slots = result['slots']
    assert [(e['name'], e['type']) for e in slots['entities']] == [(university, 'university')]
    assert slots['topic'] == '推理优化模型'
    assert slots['question'] == question
    assert result['ready'] and result['task_snapshot']['owner_id'] == 'reader'
    mention, = result['entity_mentions']
    assert question[mention['start']:mention['end']] == university
    assert not mention['verified_identity']
    searches = result['research_strategy']['source_followup']['discovery_queries']
    assert set(searches) == {'overview', 'work', 'team'}
    assert searches['overview'] == university + ' 推理优化模型'
    for text in searches.values():
        assert university in text and slots['topic'] in text


def test_affiliation_alone_does_not_order_an_institutional_study():
    question = '我是东南大学的学生，想了解推理优化模型'
    context = {'entities': [{'name': '东南大学', 'entity_id': 'old-school'}]}
    result = preview(question, context=context, depth='deep')
    assert result['slots']['entities'] == []
    assert result['research_strategy']['investigation'] == 'question_and_evidence'
    assert 'workload' not in recommend_limits({'query': question, 'query_options': {'depth': 'deep'}})['basis']


def test_work_and_team_searches_do_not_reintroduce_the_requesters_school():
    question = '我就读于东南大学，调研南京大学的推理优化模型'
    result = preview(question)
    dag = DAGDefinition(dag_name='research', nodes=[
        PlanNode(node_id='work', node_type='search', query='东南大学 论文'),
        PlanNode(node_id='team', node_type='search', query='东南大学 团队'),
    ])
    anchored = anchor_plan(dag, question, result['research_strategy'], None, public_context=True)
    assert len(anchored.nodes) == 3
    for node in anchored.nodes:
        assert '南京大学' in node.query and '推理优化模型' in node.query
        assert '东南大学' not in node.query


def test_explicit_target_wins_over_affiliation_and_is_not_duplicated():
    result = preview('我来自东南大学，调研南京大学的推理优化模型',
                     entities=[{'entity_id': 'selected', 'name': '南京大学'}])
    assert [item['entity_id'] for item in result['slots']['entities']] == ['selected']
    assert result['slots']['topic'] == '推理优化模型'
    assert result['research_strategy']['source_followup']['discovery_queries']['overview'] == '南京大学 推理优化模型'


def test_two_named_universities_do_not_merge_into_one_target():
    result = preview('对比东南大学和南京大学的推理优化模型')
    assert [item['name'] for item in result['slots']['entities']] == ['东南大学', '南京大学']
    assert result['slots']['topic'] == '推理优化模型'


def test_report_scope_identifies_the_subject_without_assigning_an_affiliation():
    question = '东南大学的推理优化模型的研究'
    payload = _synthesis_question({'user_query': question, 'query_understanding': preview(question)})
    scope = json.loads(payload.splitlines()[-1])['scope']
    assert scope.get('topic') == '推理优化模型'
    assert [item['name'] for item in scope['entities']] == ['东南大学']


def test_school_only_request_does_not_search_for_the_speakers_affiliation():
    result = preview('我是东南大学的学生，调研南京大学')
    searches = result['research_strategy']['source_followup']['discovery_queries']
    assert searches.get('overview') == '南京大学'
    assert all('东南大学' not in text for text in searches.values())
