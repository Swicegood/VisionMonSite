from datetime import datetime, timedelta
from unittest import TestCase
from monitor.scheduled_tasks import structured_presence


class Evidence(TestCase):
    def test_pair(self):
        start=datetime(2026,1,1,10,30)
        def row(offset,key,state="present",delay=1,event="kitchen_presence"):
            t=start+timedelta(seconds=offset)
            return t+timedelta(seconds=delay),"A person is standing.",key,t,event,state,"Qwen3VL-8B-Instruct-Q8_0-v1"
        first=row(1,1)
        for other in [row(61,1),row(60,2),row(61,2,"absent"),row(61,2,"uncertain"),
                      row(61,2,event="altar_curtain"),row(1,2,delay=70)]:
            self.assertFalse(structured_presence([first,other]))
        self.assertTrue(structured_presence([first,row(61,2)]))
        self.assertTrue(structured_presence([first,row(61,2,None)]))
