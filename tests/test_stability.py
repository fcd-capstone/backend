import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import FIELDS
from app.analysis import load_config
from app.stability import (
    ROOT, WINDOW_START, _baseline_flags, _candidate_engine_config, _deduplicate_window, _minute_means,
    benchmark,
)


class StabilityReplayTests(unittest.TestCase):
 def test_candidate_config_is_separate_and_thresholds_are_explicit(self):
  path=ROOT/'rules.candidate.json'
  candidate=load_config(path)
  config,settings=_candidate_engine_config(candidate,candidate['candidate_settings'])
  self.assertFalse(candidate['enabled'])
  self.assertEqual(candidate['rules'],[])
  self.assertFalse(config['enabled'])
  self.assertEqual(len(config['rules']),6)
  self.assertEqual(settings['pm_relative_drop_less_than'],.5)
  self.assertEqual(config['rules'][0]['conditions'][1]['threshold'],-5)
  self.assertEqual(config['rules'][-2]['conditions'][0]['threshold'],100)
  self.assertEqual(config['rules'][-1]['conditions'][0]['node'],'node-b')
  self.assertEqual(candidate['priority_scoring']['weights'],
                   {'risk':40,'rate':15,'affected_scope':15,'duration':20,'zone_criticality':10})
 def test_minute_mean_baseline_uses_strict_thresholds_and_pm_or(self):
  rows=[
   {'ts':5,'co2':900,'pm25':50,'pm10':90},
   {'ts':35,'co2':1100,'pm25':50,'pm10':90},
   {'ts':65,'co2':1100,'pm25':36,'pm10':None},
   {'ts':95,'co2':1100,'pm25':35,'pm10':75},
  ]
  means=_minute_means(rows,0,2)
  self.assertEqual(means[0],{'co2':1000,'pm25':50,'pm10':90})
  self.assertEqual(_baseline_flags(means),{0:False,1:True})
  self.assertIsNone(_baseline_flags({0:{'co2':None,'pm25':None,'pm10':None}})[0])
 def test_deduplication_is_by_node_and_timestamp_in_half_open_window(self):
  rows=[
   {'node':'node-a','ts':10},
   {'node':'node-a','ts':10,'duplicate':True},
   {'node':'node-b','ts':10},
   {'node':'node-a','ts':9},
   {'node':'node-b','ts':20},
  ]
  unique,duplicates=_deduplicate_window(rows,10,20)
  self.assertEqual([(row['node'],row['ts']) for row in unique],
                   [('node-a',10),('node-b',10)])
  self.assertEqual(duplicates,1)
 def test_empty_requested_interval_fails_instead_of_reporting_zero_events(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'empty.csv'
   with path.open('w',newline='') as output:
    csv.writer(output).writerow(FIELDS)
   with patch('app.stability.load_calibration',return_value={}):
    with self.assertRaisesRegex(ValueError,'No records found'):
     benchmark(tmp,ROOT/'rules.candidate.json',csv_path=path)
 def test_benchmark_replays_candidate_settings_through_engine(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'synthetic.csv'
   with path.open('w',newline='') as output:
    writer=csv.DictWriter(output,fieldnames=FIELDS);writer.writeheader()
    for second in range(71):
     for node in ('node-a','node-b'):
      tvoc=300 if node=='node-a' and second>=31 else 100
      values=dict.fromkeys(FIELDS,'')
      values.update(node=node,boot=1,seq=second,ts=WINDOW_START+second,recv_ts=second,
                    temp=20,humid=50,eco2=500,tvoc=tvoc,pm1=10,pm25=40,pm10=60,
                    motion=0,co2=1200 if node=='node-a' else '',dp=0 if node=='node-a' else '')
      writer.writerow(values)
   calibration={'params':{},'version':'synthetic-test-only','sha256':'test'}
   with patch('app.stability.load_calibration',return_value=calibration):
    result=benchmark(tmp,ROOT/'rules.candidate.json',
                     overrides={'tvoc_delta_a_greater_than':50},csv_path=path)
  self.assertEqual(result['minute_count'],2880)
  self.assertEqual(result['baseline_a']['alarm_minute_count'],2)
  self.assertEqual(result['candidate']['event_count'],1)
  self.assertEqual(result['candidate']['event_count_by_rule'],
                   {'candidate-node-a-tvoc-delta':1})


if __name__=='__main__':unittest.main()
