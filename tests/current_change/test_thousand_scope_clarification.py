"""Choosing a deep web clarification must deliver the plan the user saw."""
import pytest

from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query


@pytest.mark.parametrize('constraint', ['', '最多搜索1500个网页，最多阅读180个网页'])
def test_deep_web_option_reports_the_result_of_applying_it(constraint):
    def preview(**selection):
        return interpret_query(
            '先小范围摸底，再搜索上千个网页，实际阅读240个网页',
            QueryOptions(additional_constraints=constraint, **selection),
            DeliveryRequest(), owner_id='researcher', organization=None, skill_context={}, request_limits={},
        )

    question = next(q for q in preview()['clarifications'] if q['id'] == 'scope_tier_ambiguity')
    option = next(o for o in question['suggested_options'] if o['option_id'] == 'deep_web')
    selected = preview(**option['patch']['query_options'])
    assert selected['ready']
    scope = selected['scope_contract']
    assert scope['tier'] == 'deep_web'
    for key, unit in [('target_discovered_urls', '个候选网址'), ('target_fetched_pages', '页正文'), ('crawl_waves', '轮')]:
        assert f"{scope[key]} {unit}" in option['label']
