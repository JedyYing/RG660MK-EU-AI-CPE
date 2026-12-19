import subprocess as sp,time,json,urllib.request as req
def stats():
    return sp.check_output(['adb','-s','d59986b4','shell','cat /proc/uptime /sys/kernel/debug/qcom_stats/cdsp*'],text=True).strip()
def ask():
    data=dict(model='q3.gguf',stream=False,max_tokens=48,messages=[dict(role='system',content='你是部署在 MT200 端侧设备上的本地模型，只答一句简体中文。'),dict(role='user',content='用一句话说明你在哪里运行')])
    start=time.monotonic()
    with req.urlopen('http://127.0.0.1:18091/v1/chat/completions',json.dumps(data).encode(),timeout=30) as r:
        x=json.load(r)
    print('wall',time.monotonic()-start,x['choices'][0]['message']['content'],x['meta'])
    assert x['meta']['npu'] and x['meta']['resident']
print('baseline');ask()
print('simultaneous')
p=sp.Popen(['ssh','mt200','cd ~/aicpe/dsp; bash probe.sh 1 5000 >/dev/null && grep -c "QnnGraph_execute done. status 0x0" run1.log; sha256sum out1/Result_0/result.raw'])
time.sleep(1)
print(stats());ask();print(stats());print('other process running',p.poll() is None)
p.wait(timeout=30)
