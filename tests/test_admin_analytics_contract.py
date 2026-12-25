"""Only the newly requested administrator metric contract; no existing suites."""
import unittest

from datetime import date,datetime,UTC
from app.admin_analytics import summarize,window_bounds


class AdminMetricContract(unittest.TestCase):
    def test_date_window_uses_beijing_days_and_rejects_inversion(self):
        start,end=window_bounds(date(2026,11,1),date(2026,11,1))
        self.assertEqual(start,datetime(2026,10,31,16,tzinfo=UTC))
        self.assertEqual(end,datetime(2026,11,1,16,tzinfo=UTC))
        with self.assertRaises(ValueError):window_bounds(date(2026,11,2),date(2026,11,1))

    def test_roots_receipts_and_unknown_cost_are_distinct(self):
        roots=[{'id':'root-a','owner_id':'u1','status':'completed','used_tokens':300,'max_tokens':1000},
               {'id':'root-b','owner_id':'u2','status':'paused','used_tokens':80,'max_tokens':200}]
        calls=[{'id':'call-a','session_id':'root-a','model':'m','stage':'report','status':'settled',
                'tokens':120,'cost_known':True,'cost_usd':.04},
               {'id':'call-a','session_id':'root-a','model':'m','stage':'report','status':'settled',
                'tokens':120,'cost_known':True,'cost_usd':.04},
               {'id':'call-b','session_id':'root-a','model':'m','stage':'audit','status':'unknown',
                'tokens':180,'estimated':True,'cost_known':False,'cost_usd':0},
               {'id':'call-c','session_id':'root-b','model':'m','stage':'analysis','status':'inflight',
                'tokens':0,'reserved_tokens':70,'cost_known':False}]
        value=summarize(roots,calls,[],users=[{'id':'u1'},{'id':'u2'}])
        self.assertEqual(value['overview']['tasks'],2)
        self.assertEqual(value['overview']['used_tokens'],380)
        self.assertEqual(value['usage']['model_calls'],3)
        self.assertEqual(value['usage']['settled_tokens'],300)
        self.assertEqual(value['usage']['reserved_tokens'],70)
        self.assertAlmostEqual(value['usage']['known_cost_usd'],.04)
        self.assertEqual(value['usage']['unknown_cost_calls'],1)
        self.assertEqual(value['usage']['inflight_calls'],1)

    def test_quality_counts_only_recorded_effective_scope(self):
        rows=[{'id':'a','status':'completed','audit_status':'passed','reader_status':'passed',
               'required_claims':8,'supported_claims':8,'exempt_claims':2,'revision_events':3},
              {'id':'b','status':'paused','audit_status':'incomplete','reader_status':'unrecorded',
               'required_claims':4,'supported_claims':2,'exempt_claims':1}]
        quality=summarize(rows,[],[])['quality']
        self.assertEqual(quality['required_claims'],12)
        self.assertEqual(quality['supported_claims'],10)
        self.assertEqual(quality['exempt_claims'],3)
        self.assertEqual(quality['reader']['unrecorded'],1)
        self.assertEqual(quality['repeated_revision_tasks'],1)
        self.assertIsNone(quality['first_pass_rate'])
        self.assertIsNone(quality['new_issue_count'])

    def test_empty_and_untrusted_fields_do_not_fabricate_metrics(self):
        empty=summarize([],[],[])
        self.assertEqual(empty['overview']['tasks'],0)
        self.assertIsNone(empty['overview']['completion_rate'])
        self.assertIsNone(empty['usage']['model_latency']['p95_ms'])
        value=summarize([{'id':'a','status':'failed','user_query':'PRIVATE',
                         'final_report':'PRIVATE','api_key':'SECRET'}],[],[])
        self.assertNotIn('PRIVATE',str(value))
        self.assertNotIn('SECRET',str(value))


if __name__=='__main__':
    unittest.main()
