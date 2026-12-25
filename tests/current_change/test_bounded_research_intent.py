"""Current behavior contract for scale, follow-ups and the evidence stop rule."""
import json
from datetime import date

import pytest

from app.graph.compiler import _synthesis_question
from app.planning_control import PlanningPolicy, iteration_decision, tool_query_context
from app.query_rewriting import search_route
from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query
from app.research_perspectives import ingest_curation, knowledge_map, perspective_context


def preview(query, extra=''):
    return interpret_query(query, QueryOptions(additional_constraints=extra), DeliveryRequest(),
        owner_id='researcher', organization=None, skill_context={}, request_limits={},
        reference=date(2026, 1, 1))


def test_filter_preserves_units_boundaries_and_years_in_the_actual_writing_question():
    query = '筛选2024年员工500至2000人且年营收超过1.2亿元的企业'
    result = preview(query)
    assert result['temporal']['mentioned_years'] == [2024]
    scope = result['slots'].get('scale') or {}
    assert scope.get('status') == 'specified'
    staff, revenue = scope['quantities']
    assert (staff['metric'], staff['lower'], staff['upper'], staff['unit']) == ('员工人数', 500, 2000, '人')
    assert staff['lower_inclusive'] and staff['upper_inclusive']
    assert (revenue['metric'], revenue['lower'], revenue['upper'], revenue['unit']) == ('年营收', 120000000, None, '元')
    assert not revenue['lower_inclusive']
    assert query[revenue['start']:revenue['end']] == revenue['raw']
    assert json.loads(_synthesis_question({'user_query':query, 'query_understanding':result})
                      .splitlines()[-1])['scale'] == scope


@pytest.mark.parametrize('query, status, count', [
    ('筛选20家大规模企业', 'needs_definition', 1),
    ('调研大型企业', 'needs_definition', 0),
    ('2024年中国储能市场规模是多少？', 'research', 0),
    ('调研规模不限的创业团队', 'open', 0),
])
def test_unknown_values_are_not_invented_or_made_mandatory(query, status, count):
    result = preview(query)
    scope = result['slots'].get('scale') or {}
    assert scope.get('status') == status
    assert result['ready'] and len(scope['quantities']) == count
    if count:
        assert scope['quantities'][0]['unit'] == '家'


def test_correction_and_negation_are_distinct_from_inconsistent_bounds():
    query = '筛选员工至少1000人的大型企业'
    conflict = preview(query, '员工人数必须低于500人')
    assert not conflict['ready']
    assert [issue['id'] for issue in conflict['clarifications']] == ['scale_conflict']
    for request, extra in [(query, '改为员工至少五百人'), ('不是员工1000人，而是员工至少500人', '')]:
        result = preview(request, extra)
        assert result['ready']
        quantity, = result['slots']['scale']['quantities']
        assert (quantity['lower'], quantity['lower_inclusive'], quantity['upper']) == (500, True, None)
        assert quantity['source'] == ('additional_constraints' if extra else 'query')


@pytest.mark.parametrize('query, lower, upper, approx', [
    ('月活用户约1.5万至2万人', 15000, 20000, True),
    ('月活用户不少于十万人', 100000, None, False),
    ('月活用户在2到5万之间', 20000, 50000, False),
    ('月活用户最多 100,000 人', None, 100000, False),
])
def test_magnitude_and_approximation_do_not_change_the_metric(query, lower, upper, approx):
    scope = preview(query)['slots'].get('scale') or {}
    assert scope.get('status') == 'specified'
    quantity, = scope['quantities']
    assert (quantity['metric'], quantity['lower'], quantity['upper'], quantity['approximate']) == (
        '月活用户', lower, upper, approx)


def test_search_variant_uses_the_public_dimension_only_within_existing_capacity():
    def route(query, extra='', calls=10):
        context = tool_query_context({'query_understanding':preview(query, extra)}, 'search')
        return search_route('光伏企业', context, remaining_calls=calls, remaining_seconds=60)['variants']
    public = '筛选员工至少500人的光伏企业'
    variants = route(public)
    assert len(variants) == 2
    assert variants[1]['query'] == '光伏企业 员工人数至少500人'
    assert route(public, calls=1) == variants[:1]
    assert route('筛选大型光伏企业', '员工至少500人') == variants[:1]


def test_short_answer_inherits_only_a_unique_compatible_dimension():
    original = '调研员工不少于1000人的企业，并覆盖100篇论文'
    updated = preview(original, '改为至少500人')
    assert updated['ready']
    values = updated['slots']['scale']['quantities']
    assert [(row['metric'], row['lower']) for row in values] == [('论文数', 100), ('员工人数', 500)]
    assert not preview(original, '少于500人')['ready']
    switched = preview(original, '不按员工人数筛选，改用年营收至少两亿元')
    assert [row['metric'] for row in switched['slots']['scale']['quantities']] == ['论文数', '年营收']


def test_company_size_is_the_unknown_and_neither_a_year_nor_a_gate():
    result = preview('查明2024年两家公司的员工规模')
    assert result['slots'].get('scale', {}).get('status') == 'research'
    assert result['temporal']['mentioned_years'] == [2024]
    assert [row['unit'] for row in result['slots']['scale']['quantities']] == ['家']
    assert preview('筛选大型企业', '不限人数')['slots']['scale']['status'] == 'open'


def test_unrelated_subjects_and_long_series_are_not_one_impossible_filter():
    data = preview('甲公司员工500人，乙公司员工2000人，分析供应链')
    assert data['ready'] and data['temporal']['mentioned_years'] == []
    series = preview('列出各组样本，按原始口径比较' + '、'.join(f'{n}家' for n in range(1, 17)))
    assert series['ready']
    summary = series['slots']['scale']
    assert len(summary['quantities']) + summary.get('omitted_count', 0) == 16


def test_indefinite_chinese_magnitudes_are_not_exact_thresholds():
    result = preview('调研拥有数百万用户的大型企业')
    assert result['slots']['scale']['status'] == 'needs_definition'
    assert result['slots']['scale']['quantities'] == []
    annual = preview('筛选年营收100到200万元且不限人数的公司')
    quantity, = annual['slots']['scale']['quantities']
    assert (quantity['lower'], quantity['upper'], quantity['unit']) == (1000000, 2000000, '元')
    goal = preview('筛选年营收超过一万亿元的公司')
    assert goal['slots']['scale']['quantities'][0]['lower'] == 10**12


def curated():
    state = {'task_id':'task', 'session':{'owner_id':'researcher'}, 'user_query':'如何衡量？',
        'plan_manifest':{'plan_version':'v1', 'perspectives':[
            {'perspective_id':str(i), 'node_ids':['evidence'], 'label':str(i), 'question':f'视角{i}怎么看？'}
            for i in range(6)]},
        'collected_evidence':[{'evidence_id':'report', 'content':'公开披露的范围'}],
        'accepted_tool_operations':{'op':{'plan_version':'v1', 'node_id':'evidence',
            'status':'accepted', 'evidence_ids':['report']}}}
    state.update(ingest_curation(state, [{'perspective_id':str(i), 'summary':'方法附录提供了统计说明',
        'evidence_ids':['report'], 'followup_questions':['如何衡量?', f'视角{i}怎么看？', f'指标{i}缺什么？']}
        for i in range(6)]))
    return state


def test_open_questions_share_one_allowance_and_lost_access_cannot_drive_the_next_plan():
    state = curated()
    view = knowledge_map(state)
    assert [item['curation']['followup_questions'] for item in view['questions']] == [
        ['指标0缺什么？'], ['指标1缺什么？'], ['指标2缺什么？'], [], [], []]
    assert view['followup_policy']['offered'] == 3
    assert perspective_context(state) == view['questions']
    state['collected_evidence'] = []
    assert knowledge_map(state)['followup_policy']['offered'] == 0


def test_shared_question_is_offered_once_without_erasing_distinct_measurements():
    state = curated()
    state.update(ingest_curation(state, [
        {'perspective_id':str(i), 'evidence_ids':['report'], 'summary':'同一披露',
         'followup_questions':questions} for i, questions in enumerate([
             ['样本口径？', '1.2亿是否含海外？'], ['样本口径?', '12亿是否含海外？']])]))
    derived = knowledge_map(state)
    choices = [q for row in derived['questions'] for q in row.get('curation', {}).get('followup_questions', ())]
    assert choices == ['样本口径？', '1.2亿是否含海外？', '12亿是否含海外？']
    assert derived['followup_policy']['reason'] == 'duplicates_removed'
    state['session']['owner_id'] = 'unrelated'
    assert knowledge_map(state)['followup_policy']['offered'] == 0


def test_same_shared_gap_cannot_buy_another_round_without_new_material():
    state = curated()
    policy = PlanningPolicy()
    state.update(revision_needed=True, verification={'needs_revision':True, 'revision_focus':'缺少样本量？',
        'total_claims':2, 'verified_claims':1})
    first = iteration_decision(state, policy)
    assert first['action'] == 'replan'
    state.update(iteration_control=first, revision_count=1)
    state['verification']['revision_focus'] = '缺少样本量?'
    stalled = iteration_decision(state, policy)
    assert (stalled['action'], stalled['reason']) == ('report', 'repeated_focus_without_new_material')
    state['collected_evidence'].append({'evidence_id':'annex', 'content':'方法补刊包含抽样口径'})
    assert iteration_decision(state, policy)['action'] == 'replan'
    state['budget_state'] = {'hard_stop_reason':'deadline'}
    assert iteration_decision(state, policy)['action'] == 'report'


def test_compound_market_target_and_staff_filter_are_both_available_for_research():
    result = preview('2024年市场规模是多少，筛选员工500人以上的大型企业')
    scale = result['slots']['scale']
    assert result['ready'] and result['temporal']['mentioned_years'] == [2024]
    assert scale.get('research_metrics') == ['市场规模']
    staff, = scale['quantities']
    assert (staff['metric'], staff['lower'], staff['upper'], staff['lower_inclusive']) == ('员工人数', 500, None, True)
    assert preview('2024年市场规模是多少，筛选大型企业')['slots']['scale']['status'] == 'needs_definition'


@pytest.mark.parametrize('query,low_closed,high_closed', [
    ('要求至少500人且不超过1000人', True, True),
    ('员工超过500人且低于1000人', False, False),
    ('员工少于1000人并且至少500人', True, False),
])
def test_compound_conjunction_is_one_interval_in_either_order(query, low_closed, high_closed):
    result = preview(query)
    assert result['ready'] and len(result['slots']['scale']['quantities']) == 1
    interval, = result['slots']['scale']['quantities']
    assert (interval['lower'], interval['upper']) == (500, 1000)
    assert (interval['lower_inclusive'], interval['upper_inclusive']) == (low_closed, high_closed)
    assert query[interval['start']:interval['end']] == interval['raw']


def test_compound_contradictory_bounds_are_detected_even_in_a_larger_comparison():
    result = preview('对比各家企业，员工必须至少1000人且少于1000人')
    assert not result['ready']
    assert [issue['id'] for issue in result['clarifications']] == ['scale_conflict']
    fixed = preview('对比各家企业，员工必须至少1000人且少于1000人', '员工改为500到1000人')
    assert fixed['ready'] and len(fixed['slots']['scale']['quantities']) == 1


def test_compound_money_keeps_the_requested_currency_and_does_not_imply_an_exchange_rate():
    result = preview('对比营收1亿美元与1亿元的企业')
    assert result['ready']
    assert [(row['metric'], row['unit'], row['lower']) for row in result['slots']['scale']['quantities']] == [
        ('营收', '美元', 100000000), ('营收', '元', 100000000)]
    corrected = preview('筛选营收1亿美元的企业', '改为1亿元')
    final, = corrected['slots']['scale']['quantities']
    assert (final['metric'], final['unit']) == ('营收', '元')
    mixed = preview('只看营收从1亿元到2亿美元的公司')
    assert not mixed['ready']
    assert [row['unit'] for row in mixed['slots']['scale']['quantities']] == ['元', '美元']


def test_compound_correction_under_two_person_metrics_needs_an_explicit_subject():
    query = '员工至少500人，月活用户超过1万人'
    ambiguous = preview(query, '改为至少2000人')
    assert ambiguous['ready'] and ambiguous['slots']['scale']['status'] == 'needs_definition'
    unresolved, = ambiguous['slots']['scale']['unresolved']
    assert set(unresolved['candidate_metrics']) == {'员工人数', '月活用户'}
    assert unresolved['lower'] == 2000 and not ambiguous['slots']['scale']['quantities']
    updated = preview(query, '员工改为至少2000人')
    assert updated['ready']
    assert {(item['metric'], item['lower']) for item in updated['slots']['scale']['quantities']} == {
        ('月活用户', 10000), ('员工人数', 2000)}


def test_compound_next_round_same_questions_but_different_review_wording_still_stops():
    state = curated()
    state.update(revision_needed=True, verification={'needs_revision':True, 'revision_focus':'核对缺少的指标',
        'total_claims':2, 'verified_claims':1})
    first = iteration_decision(state, PlanningPolicy())
    state.update(iteration_control=first, revision_count=1)
    state['verification']['revision_focus'] = '查证待核数据'
    again = iteration_decision(state, PlanningPolicy())
    assert (again['action'], again['reason']) == ('report', 'repeated_focus_without_new_material')
    state.update(ingest_curation(state, [{'perspective_id':'0', 'evidence_ids':['report'], 'summary':'另一个问题',
        'followup_questions':['成本统计是否含税？']}]))
    state['verification']['revision_focus'] = '核对缺少的指标'
    assert iteration_decision(state, PlanningPolicy())['action'] == 'replan'


def test_deferred_scale_decision_keeps_sample_and_research_target_without_another_prompt():
    query = '调研20家大型企业，市场规模是多少'
    result = preview(query, '不用追问，按公开口径直接研究')
    scope = result['slots']['scale']
    assert result['ready'] and scope['status'] == 'open'
    assert scope['research_metrics'] == ['市场规模']
    assert [(q['unit'], q['lower']) for q in scope['quantities']] == [('家', 20)]
    delivered = json.loads(_synthesis_question({'user_query':query, 'query_understanding':result}).splitlines()[-1])
    assert delivered['scale']['status'] == 'open' and delivered['scale']['unresolved'] == []


def test_deferred_scale_decision_cannot_override_a_later_clear_correction():
    result = preview('原来员工人数不限，改为员工至少600人且年营收超过1亿元')
    assert [(q['metric'], q['lower']) for q in result['slots']['scale']['quantities']] == [
        ('员工人数', 600), ('年营收', 100000000)]


@pytest.mark.parametrize('amount, expected', [('2 亿元', 200000000), ('1.25　亿 元', 125000000),
                                               ('3.5 万元', 35000)])
def test_spaced_magnitude_in_preview_preserves_value_metric_operator_and_source(amount, expected):
    extra = '员工至少 500 人，年营收不低于 ' + amount
    result = preview('比较大规模研究团队的交付周期与人员配置', extra)
    assert result['ready']
    staff, income = result['slots']['scale']['quantities']
    assert (staff['metric'], staff['lower'], staff['upper']) == ('员工人数', 500, None)
    assert (income['metric'], income['lower'], income['upper'], income['unit']) == ('年营收', expected, None, '元')
    assert income['lower_inclusive'] and income['source'] == 'additional_constraints'
    assert extra[income['start']:income['end']] == income['raw']
