import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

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
        self.assertEqual(audio, b''.join(frame(i)[1] for i in range(339, 416)))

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
        self.assertEqual(len(next(it)), 16 * 1024)
        self.assertEqual(len(next(it)), 49 * 1024)

    def test_text(self):
        for text in ('你好，小皮！', '你好小 p', '小皮', '你好小平', '', None):
            self.assertFalse(command_text(text))
        self.assertEqual(command_text('你好小皮，开灯'), '开灯')
        self.assertEqual(command_text('你好小皮你好小皮关灯'), '关灯')
        self.assertEqual(command_text('小皮打开灯'), '小皮打开灯')
        self.assertEqual(command_text('说你好小皮'), '说你好小皮')

    def test_offline(self):
        va = Mock(EXIT_WORDS=[], WORK_WORDS=[])
        va.classify.return_value = ('LLM_OR_HERMES', {})
        self.assertIn('本地', reply(va, '问题'))
        va.dispatch.assert_not_called()
        va.respond.assert_not_called()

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
