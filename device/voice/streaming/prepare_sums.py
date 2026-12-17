"""Pre-render all single-digit sums off-device using vits-zh-hf-fanchen-C."""
import array
import sys
import wave
from pathlib import Path
from stream_wake import spoken_calculation
import sherpa_onnx as s

def render(folder, output):
    model=s.OfflineTtsVitsModelConfig(model=str(folder/'vits-zh-hf-fanchen-C.onnx'),
        lexicon=str(folder/'lexicon.txt'),tokens=str(folder/'tokens.txt'),dict_dir=str(folder/'dict'))
    tts=s.OfflineTts(s.OfflineTtsConfig(model=s.OfflineTtsModelConfig(vits=model,num_threads=3)))
    output.mkdir(exist_ok=True)
    for a in range(10):
        for b in range(10):
            text=spoken_calculation(f'{a}+{b}',a+b)
            audio=tts.generate(text,sid=0,speed=1.0)
            data=array.array('h',(int(max(-1,min(1,x))*30000) for x in audio.samples))
            with wave.open(str(output/(text+'.wav')), 'wb') as w:
                w.setparams((1,2,audio.sample_rate,0,'NONE',''))
                w.writeframes(data.tobytes())

if __name__=='__main__':
    render(Path(sys.argv[1]),Path(sys.argv[2]))
