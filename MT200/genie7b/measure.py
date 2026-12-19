import subprocess,time,json,urllib.request
def counts():
    t=time.monotonic()
    data=subprocess.check_output(['adb','shell','cat /proc/uptime /sys/kernel/debug/qcom_stats/cdsp*'],text=True)
    return [float(data.split()[0])]+[int(l.split()[-1]) for l in data.splitlines() if 'Accumulated Duration' in l]
body=json.loads(open('test').readlines()[1])
body.update(stream=False,model='q3.gguf')
for i in range(4):
    a=counts()
    if i:
        t=time.monotonic()
        with urllib.request.urlopen('http://127.0.0.1:18091/v1/chat/completions',json.dumps(body).encode(),timeout=30) as r:
            data=json.load(r)
        print('total',time.monotonic()-t,data['meta'])
    else:time.sleep(3)
    b=counts()
    print(a,b, 'cdsp awake proxy',100*(1-(b[1]-a[1])/(b[2]-a[2])))
