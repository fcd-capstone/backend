import unittest

from app.evaluate import _leave_one_run_out, _overlaps_other_run, _pre_event_baseline


class OfflineEvaluationTests(unittest.TestCase):
 def test_buffered_pre_event_baseline_excludes_recent_and_post_event_data(self):
  rows=[{'ts':t,'eco2':t,'tvoc':2*t} for t in range(61)]
  rows[35]['eco2']=10000
  rows[35]['tvoc']=20000
  baseline=_pre_event_baseline(rows,list(range(61)),50,10)
  self.assertEqual(baseline,{'eco2':22,'tvoc':44})
  self.assertIsNone(_pre_event_baseline(rows,list(range(61)),50,26))
 def test_overlapping_event_or_baseline_is_excluded(self):
  run={'run':1,'start_ts':100,'end_ts':110}
  self.assertTrue(_overlaps_other_run(run,[run,{'run':2,'start_ts':60,'end_ts':70}]))
  self.assertTrue(_overlaps_other_run(run,[run,{'run':2,'start_ts':105,'end_ts':115}]))
  self.assertFalse(_overlaps_other_run(run,[run,{'run':2,'start_ts':40,'end_ts':60}]))
 def test_leave_one_run_out_returns_confusion_matrix_without_run_rows(self):
  vectors={
   1:('a',{'x':0.0}),
   2:('a',{'x':1.0}),
   3:('b',{'x':10.0}),
   4:('b',{'x':11.0}),
  }
  result=_leave_one_run_out(vectors)
  self.assertEqual(result['confusion_matrix'],{'a':{'a':2,'b':0},'b':{'a':0,'b':2}})
  self.assertEqual(result['scored_run_count'],4)
  self.assertNotIn('predictions',result)
 def test_unscorable_loo_is_not_reported_as_zero_accuracy(self):
  result=_leave_one_run_out({1:('a',{'x':1.0})})
  self.assertIsNone(result['accuracy'])
  self.assertEqual(result['scored_run_count'],0)
  self.assertEqual(result['unscored_loo_run_count'],1)


if __name__=='__main__':unittest.main()
