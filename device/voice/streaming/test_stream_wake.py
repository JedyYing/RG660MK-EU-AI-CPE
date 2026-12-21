import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import sys

from stream_wake import FRAME, commands, command_text, listen, reply
from integrate import integrate


def frame(index):
    return index * FRAME, index.to_bytes(2, 'little') * FRAME


class Tests(unittest.TestCase):
    def test_long_idle_and_overlap(self):
        source = iter(frame(i) for i in range(1, 500))
        seen = []
        def infer(data):
            seen.append(data)
            return b'K' if len(seen) == 401 else b'-'
        end, prefix = listen(source.__next__, infer, Mock())
        self.assertEqual(seen, [b'R'] + [b'K' + frame(i)[1] for i in range(1, 401)])
        self.assertEqual(len(prefix), 62)
        def vad(data):
            return b'E' if data[1:] == frame(415)[1] else b'V'
        audio = next(commands(end, prefix, source.__next__, vad, Mock()))
        self.assertEqual(audio, b''.join(frame(i)[1] for i in range(339, 421)))

    def test_silence_timeout(self):
        source = iter(frame(i) for i in range(1, 200))
        self.assertEqual(list(commands(0, [], source.__next__, lambda _: b'-', Mock())), [])
        self.assertEqual(next(source)[0], 158 * FRAME)

    def test_bound_long_command(self):
        source = iter(frame(i) for i in range(1, 400))
        audio = next(commands(0, [], source.__next__, lambda _: b'V', Mock()))
        self.assertLessEqual(len(audio), 320000)
        self.assertGreater(len(audio), 318000)

    def test_gap(self):
        source = iter([frame(1), frame(3)])
        with self.assertRaises(IOError):
            listen(source.__next__, lambda _: b'-', Mock())

    def test_wake_only_then_command(self):
        source = iter(frame(i) for i in range(1, 150))
        def vad(data):
            return b'E' if data[1:] in (frame(16)[1], frame(65)[1]) else b'V'
        it = commands(0, [], source.__next__, vad, Mock())
        self.assertEqual(len(next(it)), 21 * 1024)
        self.assertEqual(len(next(it)), 54 * 1024)

    def test_text(self):
        for text in ('你好，小皮！', '你好小 p', '小皮', '你好小平', '', None):
            self.assertFalse(command_text(text))
        self.assertEqual(command_text('你好小皮，开灯'), '开灯')
        self.assertEqual(command_text('你好小皮你好小皮关灯'), '关灯')
        self.assertEqual(command_text('小皮打开灯'), '小皮打开灯')
        self.assertEqual(command_text('说你好小皮'), '说你好小皮')

    def test_post_hit_silence(self):
        # Actual hit-to-end gaps on Dec 17. None should reach command ASR.
        for gap in (4, 8, 11):
            it = iter(frame(i) for i in range(63, 250))
            def vad(request):
                return b'E' if request[1:] == frame(62 + gap)[1] else (
                    b'V' if request[1:] < frame(62 + gap)[1] else b'-')
            log = Mock()
            prefix = [frame(i)[1] for i in range(1, 63)]
            self.assertEqual(list(commands(62*FRAME, prefix, it.__next__, vad, log)), [])
            log.assert_any_call('wake_only', end=(62+gap)*FRAME)
            log.assert_any_call('timeout', end=219*FRAME)

    def test_modes(self):
        va = Mock(EXIT_WORDS=[], WORK_WORDS=[])
        gateway = Mock(ModelError=RuntimeError)
        gateway.LABELS = {'hermes':'云端大模型','mt200-local':'端侧大模型','cpu-local':'无大模型模式'}
        with patch.dict(sys.modules, llm_gateway=gateway):
            for mode, label in gateway.LABELS.items():
                gateway.get_mode.return_value = mode
                gateway.ask_meta.reset_mock()
                self.assertIn(label, reply(va, '你现在是什么模式'))
                self.assertIn('小皮', reply(va, '你是谁'))
                va.classify.return_value = ('LOCAL_CALCULATOR', {'expr':'1+1'})
                va.safe_calc.return_value = '2'
                self.assertEqual(reply(va, '你好小皮，一加一等于几'), '一加一等于二。')
                va.classify.return_value = ('LOCAL_DATE_TIME', {})
                va.get_time_now.return_value = '现在是早上十点'
                self.assertEqual(reply(va, '现在几点'), '现在是早上十点')
                gateway.ask_meta.assert_not_called()
                va.classify.return_value = ('LLM_OR_HERMES', {})
                gateway.ask_meta.return_value = ('光的散射。', {'backend':mode})
                ans = reply(va, '为什么天空是蓝的')
                if mode == 'cpu-local':
                    gateway.ask_meta.assert_not_called()
                    self.assertIn('还不会', ans)
                else:
                    gateway.ask_meta.assert_called_once_with('为什么天空是蓝的', timeout=12)
                    self.assertEqual(ans, '光的散射。')

    def test_empty_wake_does_not_use_model(self):
        va, gateway = Mock(), Mock()
        with patch.dict(sys.modules, llm_gateway=gateway):
            for text in ('你好，小皮', '你好小提', '好小皮', '你好小屁啊', '你好小pi', '你好小皮你好小皮', '嗯'):
                self.assertEqual(reply(va, text), '')
            va.classify.assert_not_called()
            gateway.get_mode.assert_not_called()
            gateway.ask_meta.assert_not_called()

    def test_model_error_no_crossover(self):
        va = Mock(EXIT_WORDS=[], WORK_WORDS=[])
        va.classify.return_value = ('LLM_OR_HERMES', {})
        g = Mock(ModelError=RuntimeError, LABELS={'mt200-local':'端侧大模型'})
        with patch.dict(sys.modules, llm_gateway=g):
            g.get_mode.side_effect = RuntimeError()
            self.assertIn('读取', reply(va, '为什么天空是蓝的'))
            g.ask_meta.assert_not_called()
            g.get_mode.side_effect = None
            g.get_mode.return_value = 'mt200-local'
            g.ask_meta.side_effect = TimeoutError()
            self.assertIn('端侧大模型', reply(va, '为什么天空是蓝的'))
            g.ask_meta.assert_called_once()

    def test_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'voice_assistant.py'
            old = 'def main():\n    pass\n'
            path.write_text(old)
            integrate(path)
            integrate(path)
            self.assertEqual(path.read_text().count('streaming.stream_wake'), 1)
            self.assertEqual(path.with_suffix('.py.pre_stream').read_text(), old)

class SpeechTests(unittest.TestCase):
    def test_digit(self):
        va = Mock(EXIT_WORDS=[], WORK_WORDS=[])
        va.classify.return_value = ('LOCAL_CALCULATOR', {'expr': '1+1'})
        va.safe_calc.return_value = 2
        self.assertEqual(reply(va, '一加一等于几'), '一加一等于二。')
        va.classify.return_value = ('LOCAL_CALCULATOR', {'expr': '6+6'})
        va.safe_calc.return_value = 12
        self.assertEqual(reply(va, '六加六'), '六加六等于十二。')

    def test_clock(self):
        import wave
        from stream_wake import time_audio
        with tempfile.TemporaryDirectory() as d:
            va = Mock(TIME_CLIP_DIR=d)
            va._trim_frames.side_effect = lambda b: b
            out = d + '/result.wav'
            self.assertFalse(time_audio(va, '现在是下午7点0分', out))
            for i in [2, 11, 17, 76]:
                with wave.open(d+'/%03d.wav'%i, 'wb') as w:
                    w.setparams((1, 2, 16000, 0, 'NONE', ''))
                    w.writeframes(bytes([0, i])*800)
            for minute in [0, 59]:
                self.assertTrue(time_audio(va, '现在是下午7点%d分'%minute, out))
                with wave.open(out) as w:
                    self.assertEqual(w.readframes(4000)[1::3200], bytes([2,11,17+minute]))
            self.assertFalse(time_audio(va, '现在是12月16日，星期三', out))

    def test_spoken_equations(self):
        from stream_wake import spoken_calculation
        for expr, value, speech in [
            ('1+1', '2', '一加一等于二。'),
            ('1+2', '3', '一加二等于三。'),
            ('1-3', '-2', '一减三等于负二。'),
            ('3*2', '6', '三乘以二等于六。'),
            ('1/2', '0.5', '一除以二等于零点五。'),
            ('1+2*3', '7', '答案是七。'),
        ]:
            self.assertEqual(spoken_calculation(expr, value), speech)
        self.assertEqual(command_text('你好小皮，1.5+2.5等于几？'), '1.5+2.5等于几')

    def test_addition_clip(self):
        from unittest.mock import patch
        import stream_wake as sw
        with tempfile.TemporaryDirectory() as d, patch.object(sw, 'ROOT', Path(d)), patch.object(sw.subprocess, 'run') as play:
            (Path(d) / 'sums').mkdir()
            va = Mock(PLAY_DEV='dummy')
            names = {sw.spoken_calculation(f'{a}+{b}', a+b) for a in range(10) for b in range(10)}
            self.assertEqual(len(names), 100)
            for answer in names:
                clip = Path(d) / 'sums' / (answer + '.wav')
                clip.touch()
                self.assertEqual(sw.play_local(va, answer), 'sum_clip')
                self.assertEqual(play.call_args.args[0][-1], str(clip))
            va.local_synthesize.assert_not_called()

class AcknowledgementTests(unittest.TestCase):
    def test_silent_wake_and_full_after_prompt_window(self):
        # Prompt playback mutes 30 frames. The following window starts afresh.
        source = iter(frame(i) for i in range(1, 240))
        def play():
            for _ in range(30):
                next(source)
            return True
        ack, log = Mock(side_effect=play), Mock()
        self.assertEqual(list(commands(0, [], source.__next__, lambda _: b'-', log, ack)), [])
        ack.assert_called_once()
        log.assert_called_with('timeout', end=(12+30+157)*FRAME)

    def test_continuous_command_does_not_prompt(self):
        ack = Mock()
        source = iter(frame(i) for i in range(1, 60))
        def vad(data):
            return b'E' if data[1:] == frame(40)[1] else b'V'
        pcm = next(commands(0, [], source.__next__, vad, Mock(), ack))
        self.assertEqual(len(pcm), 45*1024)
        ack.assert_not_called()

    def test_empty_transcript_then_followup(self):
        source = iter(frame(i) for i in range(1, 100))
        def vad(data):
            if data == b'R':
                return b'R'
            return b'E' if data[1:] in (frame(20)[1], frame(60)[1]) else b'V'
        ack = Mock(return_value=True)
        it = commands(0, [], source.__next__, vad, Mock(), ack)
        next(it)
        ack.assert_not_called()
        self.assertEqual(next(it), b''.join(frame(i)[1] for i in range(21,66)))
        # Speech starts in the lookahead. Do not speak over it.
        ack.assert_not_called()

    def test_prompt_audio_is_gated(self):
        import stream_wake as sw
        import threading
        muted = threading.Event()
        def play(*a, **kw):
            self.assertTrue(muted.is_set())
        with patch.object(sw.subprocess, 'run', side_effect=play) as run:
            self.assertFalse(sw.play_ack('dummy', muted, lambda: False, Mock()))
            run.assert_not_called()
            self.assertTrue(sw.play_ack('dummy', muted, lambda: True, Mock()))
            self.assertFalse(muted.is_set())
            self.assertEqual(command_text('我在。'), '')
            run.assert_called_once()
            run.side_effect = OSError()
            self.assertTrue(sw.play_ack('dummy', muted, lambda: True, Mock()))
            self.assertFalse(muted.is_set())

class FollowupTests(unittest.TestCase):
    def setUp(self):
        self.va = Mock(EXIT_WORDS=[], WORK_WORDS=[], is_garbage=Mock(return_value=False))
        self.va.extract_city.side_effect = lambda t: '上海' if '上海' in t else None
        self.va.dispatch.return_value = ('sent', False)

    def test_bulb(self):
        for text, action in [('开灯','on'), ('你好小皮请把灯打开','on'),
                             ('把灯泡关掉','off'), ('关灯','off'), ('灯泡开了吗','status')]:
            self.assertEqual(reply(self.va, text), 'sent')
            self.assertEqual(self.va.dispatch.call_args.args[1]['action'], action)

    def test_no_implicit_switch(self):
        for text in ['别开灯','不要关灯','台灯','开灯关灯','开等','灯']:
            self.assertIn('请说', reply(self.va, text))
        self.va.dispatch.assert_not_called()

    def test_wake_homophone(self):
        self.assertEqual(command_text('一好小皮一加一等于几'), '一加一等于几')

    def test_weather(self):
        gateway = Mock()
        self.va.classify.return_value = 'WEATHER', {'city':'上海'}
        with patch.dict(sys.modules, llm_gateway=gateway):
            for mode in ('cpu-local','mt200-local'):
                gateway.get_mode.return_value = mode
                self.assertIn('未启用', reply(self.va,'上海天气'))
            gateway.get_mode.return_value = 'hermes'
            self.assertIn('只能', reply(self.va,'明天上海天气'))
            self.va.get_weather_now.assert_not_called()
            self.va.get_weather_now.return_value = '上海晴'
            self.assertEqual(reply(self.va,'今天上海什么天气'),'上海晴')
            self.va.get_weather_now.side_effect = TimeoutError()
            self.assertIn('暂时', reply(self.va,'上海天气'))
            gateway.ask_meta.assert_not_called()

    def test_followup_allowed(self):
        import stream_wake as sw
        for text in ['今天上海什么天气','一加一等于几','开灯','把灯泡关掉','现在几点']:
            with patch.object(sw, 'recognize', return_value=text):
                self.assertEqual(sw.followup_text(self.va,b''),text)
        for text in ['我刚才说开灯','讲故事','不要开灯','今天天气真好']:
            with patch.object(sw, 'recognize', return_value=text):
                self.assertFalse(sw.followup_text(self.va,b''))
        self.va.classify.return_value = 'LLM_OR_HERMES', {}
        with patch.object(sw, 'model_reply') as model:
            self.assertFalse(reply(self.va,'现在几点',followup=True))
            model.assert_not_called()

    def test_followup_timeout_and_new_wake(self):
        for stop in [30,305]:
            def worker(data):
                if data == b'K'+frame(stop)[1]:
                    return b'K'
                return b'-'
            infer, follow = Mock(side_effect=worker), Mock()
            source = iter(frame(i) for i in range(1,320))
            self.assertEqual(listen(source.__next__,infer,Mock(),follow)[0],stop*FRAME)
            self.assertEqual(sum(c.args[0][:1]==b'V' for c in infer.call_args_list),min(250,stop-1))
            follow.assert_not_called()

    def test_followup_segment(self):
        def infer(data):
            if data.startswith(b'V'):
                return b'E' if data[1:]==frame(24)[1] else b'V'
            return b'-'
        source = iter(frame(i) for i in range(1,30))
        follow = Mock(return_value='开灯')
        self.assertEqual(listen(source.__next__,infer,Mock(),follow),(None,'开灯'))
        self.assertEqual(len(follow.call_args.args[0]),29*FRAME*2)

class EnergyTests(unittest.TestCase):
    def run_levels(self, levels):
        import stream_wake as sw
        follow, log = Mock(return_value='关灯'), Mock()
        def infer(data):
            if data == b'K'+bytes(1024):
                return b'K'
            return b'-'
        source = iter(((i+1)*512,n.to_bytes(2,'little')*512)
                      for i,n in enumerate(levels+[0]))
        result = sw.listen(source.__next__, infer, log, follow)
        return result, follow, log

    def test_short_undetected_voice(self):
        result, follow, log = self.run_levels([330]*80+[1050]*12+[350]*30)
        self.assertEqual(result,(None,'关灯'))
        follow.assert_called_once()
        self.assertIn('energy', str(log.call_args_list))

    def test_voice_start_at_boundary(self):
        result, _, _ = self.run_levels([330]*244+[1050]*16+[350]*30)
        self.assertEqual(result,(None,'关灯'))

    def test_no_impulses_noise_or_idle(self):
        for levels in [[340]*60+[2000]*3+[340]*200, [350]*260,
                       [310]*260+[2000]*20+[320]*40, [310]*20+[2200]*280]:
            result, follow, _ = self.run_levels(levels)
            self.assertIsNotNone(result[0])
            follow.assert_not_called()

class BoundaryTests(unittest.TestCase):
    def test_exact_context_and_replay(self):
        import stream_wake as sw
        source = sw.AudioFrames(iter(frame(i) for i in range(1, 80)).__next__)
        def infer(data):
            if data == b'V'+frame(30)[1]:
                return b'V'
            if data == b'V'+frame(45)[1]:
                return b'E'
            return b'-'
        clip = next(commands(0, [], source, infer, Mock()))
        self.assertEqual(clip, b''.join(frame(i)[1] for i in range(18,51)))
        self.assertEqual(source(), frame(46))

    def test_gap_in_tail_aborts(self):
        import stream_wake as sw
        frames = sw.AudioFrames(iter(frame(i) for i in [21,22,24,25,26]).__next__)
        with self.assertRaises(IOError):
            frames.padded([frame(20)[1]], 20*FRAME)

    def test_wake_in_lookahead(self):
        import stream_wake as sw
        source = sw.AudioFrames(iter(frame(i) for i in range(1, 80)).__next__)
        def infer(data):
            return {b'V'+frame(6)[1]: b'V', b'V'+frame(17)[1]: b'E',
                    b'K'+frame(19)[1]: b'K'}.get(data,b'-')
        hit,_ = listen(source,infer,Mock(),lambda _: '')
        self.assertEqual(hit,19*FRAME)
        self.assertEqual(source(),frame(20))

    def test_short_retry_guard(self):
        import stream_wake as sw
        va = Mock(is_garbage=Mock(return_value=False), extract_city=Mock(return_value=None))
        for first, second, key, expected in [
                ('关灯灯','关灯','off','关灯'), ('开灯嗯','开灯','on','开灯'),
                ('关灯灯','开灯','on','灯'), ('台灯','开灯','on','灯'),
                ('开灯灯','开灯',None,'灯'), ('关灯灯','关灯','on','灯'),
                ('onedop','关灯','off','灯'), ('','开灯','on','灯'),
                ('不要开灯','开灯','on',''),('我刚才说关灯','关灯','off','')]:
            with patch.object(sw,'recognize',side_effect=[first,second]), patch.object(sw,'lamp_keyword',return_value=key):
                self.assertEqual(sw.followup_text(va,bytes(32000),Mock(),Mock()),expected)
        va.dispatch.assert_not_called()

    def test_keyword_cannot_wake_or_choose_conflicting_actions(self):
        import stream_wake as sw
        infer = Mock(side_effect=[b'R',b'O',b'F'])
        self.assertIsNone(sw.lamp_keyword(infer, bytes(2048)))
        self.assertEqual([c.args[0][:1] for c in infer.call_args_list],[b'L',b'B',b'B'])

    def test_prompt_for_partial_weather(self):
        import stream_wake as sw
        va = Mock(is_garbage=Mock(return_value=False))
        va.extract_city.return_value='上海'
        with patch.object(sw,'recognize',return_value='今天上海什么天'):
            self.assertEqual(sw.reply(va,sw.followup_text(va,bytes(32000))), '请再说一遍。')
        va.classify.assert_not_called()

    def test_empty_then_quiet_still_prompts(self):
        source = iter(frame(i) for i in range(1,220))
        def vad(request):
            if request == b'R':
                return b'R'
            if request == b'V'+frame(20)[1]:
                return b'E'
            return b'V' if request[1:]==frame(10)[1] else b'-'
        ack = Mock(return_value=True)
        self.assertEqual(len(list(commands(0,[],source.__next__,vad,Mock(),ack))),1)
        ack.assert_called_once()

class VoiceTests(unittest.TestCase):
    def test_voice_bank(self):
        import stream_wake as sw
        import wave
        with tempfile.TemporaryDirectory() as tmp, patch.object(sw,'ROOT',Path(tmp)):
            bank=Path(tmp)/'phrases'
            bank.mkdir()
            for i,name in enumerate(['h00','h12','h13','m05','上海晴','t-2']):
                sw.write_voice(bank/(name+'.wav'),bytes([0,i+2])*1600)
            target=Path(tmp)/'reply.wav'
            for text,head,tail in [('现在是早上12点0分',2,None),('现在是下午12点0分',3,None),('现在是下午1点5分',4,5)]:
                self.assertEqual(sw.phrase_audio(text,target),'clock_voice')
                with wave.open(str(target)) as f:
                    raw=f.readframes(f.getnframes())
                    self.assertEqual(raw[1],head)
                    self.assertEqual(raw[3201],tail or 0)
            self.assertEqual(sw.phrase_audio('上海现在晴，-2度',target),'weather_voice')
            with wave.open(str(target)) as f:
                raw=f.readframes(f.getnframes())
                self.assertEqual(raw[1],6)
                self.assertEqual(raw[7041],7)
            for text in ['上海现在晴，2度','上海现在阴，-2度','现在是下午1点60分','现在是下午1点6分','今天是周一']:
                self.assertIsNone(sw.phrase_audio(text,target))
            (bank/'m05.wav').write_bytes(b'bad')
            self.assertIsNone(sw.phrase_audio('现在是下午1点5分',target))

    def test_normalization(self):
        import stream_wake as sw
        quiet=bytes(16000)
        self.assertEqual(sw.level_speech(quiet,16000),quiet)
        raw=bytes([0,4])*16000
        result=sw.level_speech(raw,16000)
        self.assertEqual(len(result),len(raw))
        self.assertGreater(sw.audioop.rms(result,2),2000)
        self.assertLessEqual(sw.audioop.max(sw.level_speech(raw+bytes([255,127]),16000),2),24501)
