import unittest

from yichen_research.core.interface import QuoteResult
from yichen_research.providers.social_sba.adapter import SocialBatchProvider as Provider
from yichen_research.providers.social_sba.client import SocialBatchError, SocialBatchClient


class AudioLimits(unittest.TestCase):
    def setUp(self):
        self.url = "https://weixin.qq.com/sph/AwsGU4v7Fd"
        self.params = dict(include_transcript=True, transcript_budget_credits=6240)
        self.terms = dict(paid_tier_max_minutes_per_item=None, default_transcription_credits=3000,
                          transcript_budget_credits=6240, speech_to_text_per_minute_credits=50)
        self.q = QuoteResult("socialbatch", "post", 1, 1, 0, estimated_credits=590, reserved_credits=590,
                             items=[dict(platform="wechat_channels", input=self.url, canonical=self.url,
                                         estimated_credits=590, valid=True, unexpanded=True, max_credits_paid_tier=6240)],
                             raw=dict(transcript_pricing=self.terms, unexpanded_links=1, estimate_is_minimum=False,
                                      max_total_credits_paid_tier=6240, max_total_credits_free_tier=790))

    def test_current(self):
        self.assertEqual(Provider.quote_ceiling(self.q,self.params),6240)
        self.assertEqual(SocialBatchClient.order_body("post",[self.url],self.params)["transcript_budget_credits"],6240)
        self.assertEqual(Provider._submission_params("post",self.params)["transcript_budget_credits"],6240)
        self.terms["transcript_budget_credits"] = None
        self.q.items[0]["max_credits_paid_tier"] = self.q.raw["max_total_credits_paid_tier"] = 3540
        self.assertEqual(Provider.quote_ceiling(self.q,dict(include_transcript=True)),3540)

    def test_missing_or_untrusted_cap(self):
        for bad in [None,True,"6240",-1,0,float("inf"),590,6241]:
            self.q.raw["max_total_credits_paid_tier"]=bad
            with self.assertRaises(SocialBatchError):
                Provider.quote_ceiling(self.q,self.params)
        self.q.raw["max_total_credits_paid_tier"]=6240
        self.terms["transcript_budget_credits"]=10000
        with self.assertRaises(SocialBatchError):
            Provider.quote_ceiling(self.q,self.params)

    def test_fixed_post_shortlink(self):
        self.q.raw=dict(unexpanded_links=1,estimate_is_minimum=False)
        self.assertEqual(Provider.quote_ceiling(self.q,{}),590)
        self.q.items[0]["canonical"]="https://weixin.qq.com/sph/other"
        with self.assertRaises(SocialBatchError):
            Provider.quote_ceiling(self.q,{})
