import json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.analysis import Engine,load_config,priority
from app import server

def config(cause='equipment_fault'):
 return {'enabled':True,'version':'synthetic-test-only','window_seconds':2,'rules':[{'id':'test','cause':cause,'hold_seconds':1,'recovery_seconds':1,'priority_score':50,'conditions':[{'node':'node-a','sensor':'tvoc','feature':'value','op':'gt','threshold':10}],'recommended_actions':['테스트 조치']} ]}
def feed(e,t,v):
 return e.consume({'node':'node-a','ts':t},{'features':{'tvoc':v},'quality':{}})
class EngineTests(unittest.TestCase):
 def test_each_cause_and_merge_recover(self):
  # Tests rule mapping and lifecycle, NOT empirical cause discrimination.
  for cause in ['worker_activity','external_inflow','hvac_fault','equipment_fault','sensor_fault']:
   e=Engine(config(cause),'s',1,0)
   for t in range(6):feed(e,t,20)
   self.assertEqual(len(e.events),1);event=list(e.events.values())[0]
   self.assertEqual(event['cause'],cause);self.assertIsNone(event['confidence'])
   feed(e,6,0);feed(e,7,0)
   self.assertEqual(event['lifecycle'],'ended');self.assertEqual(event['end_reason'],'recovered')
 def test_unknown_not_recovered(self):
  e=Engine(config(),'s',1,0)
  for t in range(5):feed(e,t,20)
  for t in range(5,10):feed(e,t,None)
  self.assertEqual(len(e.active),1)
 def test_delta(self):
  c=config();c['rules'][0]['conditions'][0].update(feature='delta',threshold=1)
  e=Engine(c,'s',1,0)
  for t in range(6):feed(e,t,t*2)
  self.assertEqual(len(e.events),1)
 def test_relative_drop_and_absolute_decrease(self):
  c=config();c['rules'][0]['conditions']=[
   {'node':'node-a','sensor':'tvoc','feature':'relative_drop','op':'lt','threshold':.6},
   {'node':'node-a','sensor':'tvoc','feature':'delta','op':'le','threshold':-10},
  ]
  e=Engine(c,'s',1,0)
  for t,v in enumerate([20,20,20,9,9,9]):
   feed(e,t,v)
   if t==3:self.assertAlmostEqual(e.feature(c['rules'][0]['conditions'][0],t),.55)
  self.assertEqual(len(e.events),1)
  self.assertEqual(e.events[next(iter(e.events))]['cause'],'equipment_fault')
 def test_config_rejects_humidity(self):
  c=config();c['rules'][0]['conditions'][0]['sensor']='humid'
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'r.json';p.write_text(json.dumps(c))
   with self.assertRaises(ValueError):load_config(p)
 def test_weighted_priority_and_legacy_score(self):
  c=config();rule=c['rules'][0]
  c['priority_scoring']={'weights':dict.fromkeys(('risk','rate','affected_scope','duration','zone_criticality'),1),'ranges':{'risk':{'min':0,'max':100},'rate':{'min':0,'max':10},'affected_scope':{'min':0,'max':2},'duration':{'min':0,'max':10},'zone_criticality':{'min':0,'max':5}},'missing_policy':'zero'}
  rule['score_inputs']={'risk':100,'rate':5,'zone_criticality':5}
  score,components=priority(c,rule,{'duration':5,'affected_scope':1})
  self.assertEqual(score,70)
  self.assertEqual(len(components),5)
  self.assertEqual(components[1]['unit'],'sensor-units/second')
  legacy,legacy_components=priority(config(),config()['rules'][0])
  self.assertEqual(legacy,50)
  self.assertEqual(legacy_components,[])
 def test_no_match_not_normal(self):
  e=Engine(config(),'s',1,0)
  for t in range(5):feed(e,t,0)
  self.assertEqual(e.summary()['decision_status'],'no_rule_match');self.assertIsNone(e.summary()['cause'])
 def test_http_reports_persistence_and_seek(self):
  with tempfile.TemporaryDirectory() as d,patch.object(server,'DB_PATH',Path(d)/'test.db'):
   with TestClient(server.app) as client:
    ds=client.get('/api/v1/datasets').json()['data'][0]
    with patch.object(server,'rules_config',return_value=config()):
     s=client.post('/api/v1/sessions',json={'dataset_id':ds['id']}).json()['data']
     state=server.sessions[s['id']]
     self.assertIsNone(state['_engine']) # sample is NEVER analyzed, even with rules enabled
     state['_kind']='experiment';server.setup_analysis(state) # synthetic injected fixture only
    e=state['_engine'];start=state['start_ts']
    for t in range(5):server.persist(feed(e,start+t,20))
    base='/api/v1/sessions/'+s['id'];events=client.get(base+'/events').json()['data'];self.assertEqual(len(events),1)
    event=events[0];url=base+'/events/'+event['id']
    self.assertEqual(set(event),{
     'id','session_id','generation','version','node_ids','cause','decision_status','confidence',
     'confidence_kind','method','model_version','rule_id','rule_version','rule_sha256',
     'validation_status','started_ts','detected_ts','ended_ts','lifecycle','end_reason',
     'handling_status','priority','evidence','recommended_actions','reports','updated_at',
    })
    state['_event_timings'][event['id']]=e.event_timings[event['id']]
    ack_url=url+'/render-ack'
    ack=client.post(ack_url,json={'event_version':1})
    self.assertEqual(ack.status_code,200)
    self.assertEqual(ack.json()['data']['mode'],'replay')
    self.assertEqual(ack.json()['data']['clock'],'process_monotonic')
    self.assertGreaterEqual(ack.json()['data']['receipt_to_post_render_ack_upper_bound_ms'],ack.json()['data']['receipt_to_decision_upper_bound_ms'])
    self.assertEqual(client.post(ack_url,json={'event_version':1}).json()['data'],ack.json()['data'])
    body={'expected_version':1,'handling_status':'in_progress','note':'점검'}
    r=client.patch(url,json=body);self.assertEqual(r.status_code,200);self.assertEqual(r.json()['data']['version'],2)
    self.assertEqual(client.patch(url,json=body).status_code,409)
    self.assertEqual(client.post(ack_url,json={'event_version':3}).status_code,409)
    db=server.database()
    try:self.assertEqual(json.loads(db.execute('SELECT payload FROM analysis_events').fetchone()[0])['handling_status'],'in_progress')
    finally:db.close()
    client.patch(base+'/replay',json={'action':'seek','ts':start})
    self.assertEqual(client.get(url).status_code,404)
   server.sessions.clear()
