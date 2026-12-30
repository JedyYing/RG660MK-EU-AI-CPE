import io, tempfile, unittest, importlib, subprocess, uuid, contextlib, json
from unittest.mock import patch, Mock
from pathlib import Path
import lan_gateway as g
import guarded_hot as hot
class Test(unittest.TestCase):
    def setUp(self):
        importlib.reload(g)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        g.STATE=Path(tmp.name)
        self.boot=str(uuid.uuid4())
        for name in ('snapshot','ollama','Dialog'):
            mock=patch.object(g,name)
            setattr(self,name,mock.start())
            self.addCleanup(mock.stop)
        self.snapshot.return_value=(self.boot,9876543,False)
        self.ollama.side_effect=lambda k: [] if k=='ps' else [{'name':'q3.gguf'}]
        self.d=self.Dialog.return_value
        self.d.p.poll.return_value=None
        self.d.device=1
    def test_100_resident(self):
        for i in range(100):
            g.inspect_idle()
            self.assertIs(g.infer(g._pick()[0],{})[0],g.NPU)
        self.Dialog.assert_called_once_with(1,self.boot)
        self.assertEqual(self.d.completion.call_count,100)
        self.snapshot.assert_called_once()
    def test_failure_100_probes_and_gateway_restart(self):
        self.Dialog.side_effect=RuntimeError('1002')
        for i in range(100):
            g.inspect_idle()
        self.Dialog.assert_called_once()
        self.assertIs(g._pick()[0],g.CPU)
        # New process, same filesystem
        subprocess.run(['python3','-c',f'import lan_gateway as g;g.STATE=g.Path({str(g.STATE)!r});g.Dialog=lambda *a:exit(9);g.warm("{self.boot}");assert g.reason=="boot_locked"'],check=True)
        self.snapshot.return_value=(str(uuid.uuid4()),9876543,False)
        g.inspect_idle()
        self.assertEqual(self.Dialog.call_count,2)
    def test_query_failure(self):
        g.inspect_idle()
        self.d.completion.side_effect=ValueError()
        with patch.object(g.subprocess,'check_output') as one:
            with self.assertRaises(ValueError): g.infer(g.NPU,{})
            one.assert_not_called()
        self.d.close.assert_called_once()
        self.assertIsNone(g._pick()[0])
        g.inspect_idle()
        self.Dialog.assert_called_once()
    def test_lost(self):
        g.inspect_idle()
        self.d.p.poll.return_value=255
        self.assertIsNone(g._pick()[0])
        g.inspect_idle()
        self.Dialog.assert_called_once()
        self.d.close.assert_called_once()
    def test_preflight(self):
        for mem,busy in [(7000000,False),(9900000,True)]:
            self.snapshot.return_value=(self.boot,mem,busy)
            g.inspect_idle()
            self.assertIsNone(g._pick()[0])
        self.Dialog.assert_not_called()
        self.assertFalse(g.marker(self.boot).exists())
    def test_cpu_recheck(self):
        g.marker(self.boot).touch()
        g.inspect_idle()
        with patch.object(g.OPENER,'open',return_value=io.BytesIO(b'{}')) as call:
            self.assertIs(g.infer(g.CPU,{})[0],g.CPU)
            self.snapshot.return_value=(self.boot,3200000,False)
            with self.assertRaises(RuntimeError): g.infer(g.CPU,{})
            call.assert_called_once()
    def test_no_cpu_overlap(self):
        g.inspect_idle()
        with self.assertRaises(RuntimeError): g.infer(g.CPU,{})
    def test_startup_errors(self):
        for failure in (b'',OSError()):
            with patch.object(hot.subprocess,'Popen') as p:
                child=p.return_value
                child.stdout.readline.side_effect=[failure]
                with self.assertRaises((RuntimeError,OSError)): hot.Dialog(1,self.boot)
                child.wait.assert_called_once()
                child.stdout.close.assert_called_once()
                command=p.call_args.args[0][-1]
            subprocess.run(['sh','-n','-c',command],check=True)
    def test_real_stream_format(self):
        evt={'type':'GenieDialog_query'}
        for key in ['num-generated-tokens','num-prompt-tokens','prompt-processing-rate','token-generation-rate','time-to-first-token','token-generation-time']:
            evt[key]={'value':10}
        meta=json.dumps(dict(components=[dict(events=[evt])])).encode()
        with patch.object(hot.subprocess,'Popen') as p:
            p.return_value.stdout=io.BytesIO(b'READY\n+2\nok2 %d\nok'%len(meta)+meta)
            obj=hot.Dialog(1,self.boot)
            result=obj.completion(dict(messages=[dict(role='user',content='test')],max_tokens=32))
            self.assertEqual(result['choices'][0]['message']['content'],'ok')
            obj.close()
    def test_empty_answer_keeps_session(self):
        g.inspect_idle()
        self.d.completion.side_effect=hot.EmptyAnswer()
        with self.assertRaises(hot.EmptyAnswer): g.infer(g.NPU,{})
        self.assertTrue(g.resident())
        self.d.close.assert_not_called()
    def test_ollama_already_loaded(self):
        self.ollama.side_effect=lambda k: [{'size':4500000000}]
        g.inspect_idle()
        self.Dialog.assert_not_called()
    def test_dead_ssh_timeout(self):
        with patch.object(hot.subprocess,'Popen') as p:
            child=p.return_value
            child.stdout.readline.return_value=b'READY\n'
            child.wait.side_effect=[subprocess.TimeoutExpired('ssh',10),0]
            hot.Dialog(1,self.boot).close()
            child.terminate.assert_called_once()
            child.kill.assert_not_called()
            self.assertEqual(child.wait.call_count,2)
    def test_live_config_change_no_reload(self):
        g.inspect_idle()
        with patch.object(g,'preference',return_value=0):
            g.inspect_idle()
            self.Dialog.assert_called_once()
            self.d.close.assert_not_called()
