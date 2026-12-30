import io,json,unittest
from unittest.mock import patch
import lan_gateway as g
import llm_gateway as board

class Test(unittest.TestCase):
    def test_route(self):
        data = dict(model='q3.gguf', messages=[dict(role='user',content='你好')], max_tokens=32, stream=False)
        response = dict(model='deepseek-7b-npu',choices=[dict(message=dict(content='你好'))],
                        timings=dict(predicted_per_second=11.2))
        with patch.object(g,'dialog') as session:
            session.p.poll.return_value=None
            session.completion.return_value=response
            pick,result=g.infer(g.NPU,data)
        self.assertIs(pick,g.NPU)
        result['meta']=g._meta_for(pick,result)
        result['model']=data['model']
        with patch.object(board,'get_mode',return_value='mt200-local'),patch.object(board,'_post_local',return_value=result),patch.object(board.os,'makedirs',side_effect=OSError):
            text,meta=board.chat_meta(data['messages'])
            self.assertEqual(meta['inference']['decode_tps'],11.2)
            self.assertEqual(meta['model'],'deepseek-7b-npu')
        with patch.object(g,'dialog',None), patch.object(g.subprocess,'check_output') as cli:
            with self.assertRaises(RuntimeError):
                g.infer(g.NPU,data)
            cli.assert_not_called()
        self.assertFalse(g._meta_for(g.CPU,{'model':'q3.gguf'})['npu'])
    def test_ui(self):
        for upstream, expected in [('mt200-npu','DeepSeek-7B'),('mt200-cpu','Qwen3-8B'),('none','离线')]:
            with patch.object(board,'get_mode',return_value='mt200-local'),patch.object(board,'local_endpoint',return_value=''),patch.object(board,'gateway_status',return_value=dict(upstream_id=upstream,upstream='test')):
                self.assertEqual(board.describe()['model'],expected)
