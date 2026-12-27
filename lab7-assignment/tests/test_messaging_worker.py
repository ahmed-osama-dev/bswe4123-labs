from __future__ import annotations
import json, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from messaging import event_from_schedule, parse_event, MalformedEvent, properties, QUEUES, declare_topology, EXCHANGE, DEAD_EXCHANGE
from storage import EventStore, EventConflict
from worker import handle_delivery

def example(n=701):
    return event_from_schedule({"exam_id":f"E{n}","course_code":"CS101","day":"2027-01-10",
      "start_hour":8,"end_hour":10,"students_count":25,
      "room":{"id":"LAB-A"},"booking":{"booking_id":f"exam-E{n}"}})

class FakeChannel:
    def __init__(self, publish_failure=False):
        self.operations=[];self.publish_failure=publish_failure
    def basic_publish(self, **kwargs):
        self.operations.append(("publish",kwargs))
        if self.publish_failure: raise RuntimeError("simulated broker disconnect")
    def basic_ack(self,**kwargs): self.operations.append(("ack",kwargs))
    def basic_nack(self,**kwargs): self.operations.append(("nack",kwargs))

class ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.event=example();self.store=EventStore(self.root,"notifier")
    def tearDown(self):self.temp.cleanup()
    def deliver(self, ch, event=None, attempt=0, kind="notifier", failure_rate=0.0, body=None, store=None):
        event=event or self.event
        handle_delivery(ch,SimpleNamespace(delivery_tag=5),properties(event,attempt),
                        body if body is not None else json.dumps(event).encode(),
                        kind=kind,store=store or self.store,worker="worker-a",
                        fail_rate=failure_rate,sleep=lambda *_:None)
    def test_durable_topology(self):
        from unittest.mock import Mock
        ch=Mock();declare_topology(ch)
        self.assertEqual(ch.exchange_declare.call_count,2)
        self.assertEqual(ch.queue_declare.call_count,4)
        self.assertTrue(all(c.kwargs["durable"] for c in ch.queue_declare.call_args_list))
        bound=[c.kwargs for c in ch.queue_bind.call_args_list]
        for kind,queue in QUEUES.items():
            self.assertIn({"queue":queue,"exchange":EXCHANGE,"routing_key":"exam.scheduled"},bound)
            self.assertIn({"queue":f"{kind}.dead","exchange":DEAD_EXCHANGE,"routing_key":kind},bound)
    def test_persistent_event_properties(self):
        props=properties(self.event)
        self.assertEqual(props.delivery_mode,2);self.assertEqual(props.message_id,self.event["message_id"])
        self.assertEqual(props.headers,{"attempt":0})
    def test_stable_id(self):
        self.assertEqual(example(),example());self.assertNotEqual(example()["message_id"],example(702)["message_id"])
    def test_malformed(self):
        with self.assertRaises(MalformedEvent):parse_event(b"not json",self.event["message_id"])
        ch=FakeChannel();self.deliver(ch,body=b"not-json")
        self.assertEqual(ch.operations,[("nack",{"delivery_tag":5,"requeue":False})])
    def test_ack_after_file(self):
        ch=FakeChannel()
        old=ch.basic_ack
        def ack(**kw):
            self.assertTrue((self.root/"outbox.jsonl").read_text().strip());old(**kw)
        ch.basic_ack=ack;self.deliver(ch)
        self.assertEqual(ch.operations[-1][0],"ack")
    def test_duplicate(self):
        self.deliver(FakeChannel());self.deliver(FakeChannel(),failure_rate=1)
        self.assertEqual(len((self.root/"outbox.jsonl").read_text().splitlines()),1)
    def test_retry_same_queue_before_ack(self):
        ch=FakeChannel();self.deliver(ch,failure_rate=1)
        self.assertEqual([r[0] for r in ch.operations],["publish","ack"])
        kw=ch.operations[0][1]
        self.assertEqual(kw["routing_key"],QUEUES["notifier"]);self.assertEqual(kw["exchange"],"")
        self.assertEqual(kw["properties"].headers["attempt"],1)
        self.assertEqual(kw["properties"].message_id,self.event["message_id"])
    def test_retry_publish_failure_requeues_original(self):
        ch=FakeChannel(publish_failure=True);self.deliver(ch,failure_rate=1)
        self.assertEqual(ch.operations[-1],("nack",{"delivery_tag":5,"requeue":True}))
    def test_third_failure_dlq(self):
        ch=FakeChannel();self.deliver(ch,attempt=2,failure_rate=1)
        self.assertEqual(ch.operations,[("nack",{"delivery_tag":5,"requeue":False})])
    def test_timetable_exact_once(self):
        t=EventStore(self.root,"timetable")
        for n in range(701,731):t.apply(example(n),"time")
        for n in range(701,731):self.assertFalse(t.apply(example(n),"time"))
        records=json.loads((self.root/"timetable.json").read_text())
        ids=[e["exam_id"] for rows in records.values() for e in rows]
        self.assertEqual(len(ids),30);self.assertEqual(len(set(ids)),30)
    def test_three_writers_one_event(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(lambda n:self.store.apply(self.event,f"w{n}"),range(3)))
        self.assertEqual(sum(results),1)
        self.assertEqual(len((self.root/"outbox.jsonl").read_text().splitlines()),1)
    def test_commit_then_projection_failure_repaired(self):
        with patch.object(self.store,"project",side_effect=OSError):
            with self.assertRaises(OSError):self.store.apply(self.event,"worker-a")
        self.assertTrue(self.store.has(self.event))
        self.assertFalse(self.store.apply(self.event,"worker-b"))
        out=(self.root/"outbox.jsonl").read_text().splitlines()
        self.assertEqual(len(out),1);self.assertEqual(json.loads(out[0])["worker"],"worker-a")
    def test_conflict_to_dlq(self):
        self.store.apply(self.event,"worker-a");changed={**self.event,"course_code":"CS222"}
        ch=FakeChannel();self.deliver(ch,changed)
        self.assertEqual(ch.operations,[("nack",{"delivery_tag":5,"requeue":False})])

if __name__ == "__main__": unittest.main()
