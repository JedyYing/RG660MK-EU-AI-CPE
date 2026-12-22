import unittest
from review_duration import decisions


class ConfirmationTest(unittest.TestCase):
    def test_no_lookahead(self):
        mapping = {'W':'walking', '.':'not_walking', '?':'unknown'}
        rows = [{'state':mapping[k]} for k in 'WW.WWW..??WW']
        self.assertEqual(list(decisions(rows,3,2)),
                         [False]*5 + [True, True, False, None, None, False, False])
        self.assertEqual(list(decisions(rows,1,1)),
                         [True,True,False,True,True,True,False,False,None,None,True,True])

    def test_short_alarm(self):
        rows = [{'state':'walking'}]*4
        self.assertEqual(list(decisions(rows,5,1)),[False]*4)
