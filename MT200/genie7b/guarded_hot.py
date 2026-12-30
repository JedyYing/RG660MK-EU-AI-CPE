import uuid
import json, subprocess,time,threading
COMMAND=['ssh','-T','-oBatchMode=yes','-oConnectTimeout=4','-oServerAliveInterval=5','-oServerAliveCountMax=3','mt200',
    """cd /data/local/tmp/qnn && ulimit -c 0 && test "$(awk '/MemAvailable/{print $2}' /proc/meminfo)" -gt 7000000 && LD_LIBRARY_PATH=$PWD/lib ADSP_LIBRARY_PATH=$PWD/dsp/lib exec ~/aicpe/dialog-stream"""]
class EmptyAnswer(RuntimeError):
    """Valid complete frame, no user-visible text."""

class Dialog:
    def __init__(self, device, boot):
        if type(device) is not int or device not in (0,1):
            raise ValueError("invalid CDSP index")
        self.device=device
        command=COMMAND.copy()
        if device:
            command[-1]=command[-1].replace('/data/local/tmp/qnn','~/aicpe/dsp1')
        command[-1] = (
            'test "$(cat /proc/sys/kernel/random/boot_id)" = ' + str(uuid.UUID(boot)) +
            ' && exec 9>"$HOME/aicpe/.dialog.lock" && flock -n 9 && '
            'if pgrep -x "dialog-stream|genie-t2t-run" >/dev/null; then exit 75; '
            'else test "$?" = 1; fi && ' + command[-1])
        self.p=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        try:
            if self.read(lambda: self.p.stdout.readline(64))!=b'READY\n':
                raise RuntimeError('Genie startup failed')
        except BaseException:
            self.close()
            raise
    def read(self,fn):
        alarm=threading.Timer(90,self.p.terminate)
        hard=threading.Timer(100,self.p.kill)
        hard.daemon=True
        hard.start()
        alarm.daemon=True
        alarm.start()
        try:
            return fn()
        finally:
            alarm.cancel()
            hard.cancel()
    def query(self,data,progress=None):
        turns=[]
        for m in data['messages']:
            turns.append({'system':'','user':'User: ','assistant':'Assistant: '}[m['role']]+m['content'].strip())
        prompt=('｜begin▁of▁sentence｜'+'\n\n'.join(turns)+'\n\nAssistant: ').encode()
        p=self.p
        p.stdin.write(('%d %d\n'%(len(prompt),data['max_tokens'])).encode()+prompt)
        p.stdin.flush()
        def recv():
            prefix=bytearray()
            line=p.stdout.readline(64)
            while line.startswith(b'+'):
                count=int(line[1:])
                if not 0<count<32768-len(prefix):
                    raise ValueError("invalid token frame")
                prefix.extend(p.stdout.read(count))
                if progress:
                    text=prefix.decode(errors='ignore').split('\nUser:')[0].strip()
                    if text:
                        progress(text)
                line=p.stdout.readline(64)
            a,b=map(int,line.split())
            if not (0<a<32768 and 0<b<=16777216):
                raise ValueError('Genie frame')
            answer=p.stdout.read(a).decode(errors='ignore').split('\nUser:')[0].strip()
            events=json.loads(p.stdout.read(b))['components'][0]['events']
            ev=next(e for e in reversed(events) if e['type']=='GenieDialog_query')
            return answer,ev
        return self.read(recv)
    def completion(self,data,progress=None):
        answer,ev=self.query(data,progress)
        if not answer:
            raise EmptyAnswer("empty response")
        def value(key):
            return ev[key]['value']
        n = value('num-generated-tokens')
        return dict(model='deepseek-7b-npu',cdsp=self.device, choices=[dict(index=0,
            message=dict(role='assistant',content=answer), finish_reason='length' if n>=data['max_tokens'] else 'stop')],
            usage=dict(prompt_tokens=value('num-prompt-tokens'),completion_tokens=n),
            timings=dict(prompt_n=value('num-prompt-tokens'), predicted_n=n,
                prompt_per_second=value('prompt-processing-rate'), predicted_per_second=value('token-generation-rate'),
                prompt_ms=value('time-to-first-token')/1000,predicted_ms=value('token-generation-time')/1000))
    def close(self):
        # Reap the local SSH child. This does not guarantee DSP cleanup.
        try:
            try:
                self.p.stdin.close()
            except OSError:
                pass
            try:
                self.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.p.terminate()
                try:
                    self.p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.p.kill()
                    self.p.wait()
        finally:
            self.p.stdout.close()
