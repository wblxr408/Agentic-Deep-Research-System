"""Check published quantities against source wording and flattened PDF table cells."""

import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence


def evaluate(claim, body, *, quoted=None, tolerance=0.015):
    source = Evidence(evidence_id='study', collected_by='browser', content=body,
                      acquisition={'coverage': 'full_text'})
    row = {'claim_id': 'claim:1', 'text': claim + ' [citation:1]', 'citation_ids': [1]}
    if quoted is not None:
        row['source_checks'] = [{'evidence_id': 'study', 'source_quote': quoted, 'quote_valid': True,
                                 'quote_start': body.index(quoted), 'quote_end': body.index(quoted) + len(quoted)}]
    return verify_numeric_claims_deterministic([row], [source], rel_tol=tolerance)


@pytest.mark.parametrize('claim,body,n', [
    ('下限 200 µs，往返时延 20 μs', '200 usec lower bound, 20 microseconds RTT', 2),
    ('RTT 40 usecs', 'RTT of 0.04 msec.', 1),
    ('每端 256 KB', '256kbytes per server.', 1),
    ('Buffer 32 kilobytes', '32 KB buffer', 1),
    ('每秒 128 kbytes/s', '1.024 Mbps bit rate', 1),
])
def test_spelled_units_verify_with_original_scale(claim, body, n):
    audit = evaluate(claim, body)
    assert audit['verified_tuples'] == audit['total_numeric_tuples'] == n


@pytest.mark.parametrize('claim,body', [
    ('RTT 200 µs', '200 msec timeout'),
    ('256 KB', '256 kbits per server'),
    ('256 KB', '256 kb per server'),
    ('256 KB', '256 kbytes/s link'),
    ('256 KB', '256 kbytes per second'),
    ('256 KB', '256 KiB per server'),
    ('256 KB', '2560 kbytes per server'),
    ('1 Mbps', '1 MByte/s payload'),
])
def test_different_scale_or_dimension_stays_unverified(claim, body):
    assert evaluate(claim, body)['mismatch_count'] == 1


TABLE = """Connections
Throughput (Mbps)
1 FP core
2 FP cores
1
20184.53
1085.05
8
19262.18
12080.69
64
16749.93
14169.75
Table 2: Service throughput"""
CLAIM = '单快路径核下 1 连接约 20 Gbps，64 连接降至约 16.7 Gbps'


def test_pdf_throughput_cells_must_match_the_specific_condition_and_series():
    check = evaluate(CLAIM, TABLE, quoted=TABLE)
    assert check['verified_tuples'] == check['total_numeric_tuples'] == 2
    assert evaluate('2 FP cores, 64 connections: 14169.75 Mbps', TABLE)['verified_tuples'] == 1


@pytest.mark.parametrize('claim,body', [
    ('单快路径核下 8 连接约 16.7 Gbps', TABLE),
    ('2 FP cores, 64 connections: 16.7 Gbps', TABLE),
    ('1 FP core, 64 connections: 16.7 GBps', TABLE),
    ('64 connections: 16.7 Gbps', TABLE),
    ('1 FP core, 64 connections: 64 Mbps', TABLE),
    (CLAIM, TABLE.replace('1085.05\n', '')),
    (CLAIM, TABLE.replace('\n8\n', '\n64\n')),
    (CLAIM, TABLE.replace('Throughput (Mbps)', 'Time (ms)')),
    (CLAIM, TABLE.replace('Table 2:', 'Figure 2:')),
    (CLAIM, TABLE.replace('2 FP cores', '1 FP core')),
])
def test_no_table_match_for_wrong_or_ambiguous_cells(claim, body):
    assert evaluate(claim, body)['mismatch_count'] > 0


def test_table_keeps_precision_and_citation_boundaries():
    assert evaluate(CLAIM, TABLE, tolerance=1e-12)['mismatch_count'] == 2
    assert evaluate(CLAIM, TABLE, quoted='Service throughput')['mismatch_count'] == 2


@pytest.mark.parametrize('unit', ['MB per second', 'kbytes/sec', 'kilobytes / second', 'MiB/sec'])
def test_explicit_rate_not_silently_skipped_or_counted_as_storage(unit):
    assert evaluate(f'999 {unit}', f'1 {unit}')['mismatch_count'] == 1
    assert evaluate(f'1 {unit}', '1 ' + unit.split('/')[0].split()[0])['mismatch_count'] == 1


@pytest.mark.parametrize('rate,equivalent', [
    ('1 MB per second', '8 Mbps'), ('1 kbytes/sec', '8 kbps'),
    ('1 kilobyte / second', '8000 bps'), ('1 MiB/sec', '8388608 bps'),
])
def test_explicit_rate_must_match_bit_scale(rate, equivalent):
    assert evaluate(rate, equivalent)['verified_tuples'] == 1


@pytest.mark.parametrize('other', ['双', '两', '二', '三'])
def test_changed_series_must_not_inherit_earlier_column(other):
    audit = evaluate(f'单快路径核下 64 连接约 16.7 Gbps，{other}快路径核下 64 连接约 16.7 Gbps',
                     TABLE, quoted=TABLE)
    assert audit['verified_tuples'] == 1 and audit['mismatch_count'] == 1


def test_unrelated_prose_must_not_override_the_cited_table():
    source = TABLE + '\nUnrelated baseline: 16.7 Gbps.'
    assert evaluate('2 FP cores, 64 connections: 16.7 Gbps', source, quoted=TABLE)['mismatch_count'] == 1
    assert evaluate('单快路径核下 64 连接约 16.7 Gbps，双快路径核下 64 连接约 14.17 Gbps',
                    source, quoted=TABLE)['verified_tuples'] == 2
