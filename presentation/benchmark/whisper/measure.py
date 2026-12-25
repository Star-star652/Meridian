"""Run inside the Jetson project Conda environment with synthetic WAVs on stdin.
No requests go to the calendar or the production speech service. Only aggregates
and hashes leave the host. Never use recorded conversations as fixtures.
"""
import base64, concurrent.futures, contextlib, datetime, hashlib, io, json, os, re, signal
import socket, sqlite3, statistics, subprocess, sys, threading, time, wave
from pathlib import Path
import httpx

home = Path.home() / 'meridian'
executable = home / 'runtime/whisper.cpp-1.8.2/build/bin/whisper-server'
model = home / 'runtime/models/ggml-small.bin'

def memory():
    return int(re.search(r'MemAvailable:\s+(\d+)', Path('/proc/meminfo').read_text())[1]) // 1024

def idle():
    if ':1F91 ' in ''.join(line for line in Path('/proc/net/tcp').read_text().splitlines()
                           if len(line.split()) > 3 and line.split()[3]=='01'):
        return False
    db = home / 'data/calendar.sqlite3'
    with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro', uri=True, timeout=.1)) as conn:
        for table in ('transcripts', 'browser_audio_requests'):
            if conn.execute("SELECT 1 FROM "+table+" WHERE status IN ('queued','transcribing','processing','pending') LIMIT 1").fetchone():
                return False
    return True

def guard(limit):
    if memory() < limit or not idle():
        raise RuntimeError('Production activity or low free memory. Benchmark stopped.')

def bind_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def decode(data):
    clips = []
    for label, value in data.items():
        raw=base64.b64decode(value,validate=True)
        with wave.open(io.BytesIO(raw),'rb') as audio:
            assert (audio.getframerate(),audio.getnchannels(),audio.getsampwidth()) == (16000,1,2)
            secs=audio.getnframes()/16000
            assert 0.3<secs<15
        clips.append((label,'zh' if label=='chinese' else 'en',raw,secs))
    return clips

def timed_request(client, clip):
    name,lang,wav,seconds=clip
    begin=time.perf_counter()
    r=client.post('/inference', files={'file':('input.wav',wav,'audio/wav')},
                  data={'language':lang,'response_format':'json','temperature':'0.0','no_context':'true'})
    elapsed=time.perf_counter()-begin
    r.raise_for_status()
    text=r.json()['text'].strip()
    if not text: raise RuntimeError('No transcription')
    return dict(clip=name,seconds=round(elapsed,4),text_sha256=digest(text.encode()))

def run(backend,clips,rounds):
    guard(1536)
    port=bind_port()
    args=[str(executable),'-m',str(model),'--host','127.0.0.1','--port',str(port),'-l','zh','-t','2']
    if backend=='cpu': args+=['--no-gpu']
    p=subprocess.Popen(['nice','-n','10',*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    log=[]
    def readlog():
        for row in p.stdout:
            if b'use gpu' in row or b'using CUDA' in row: log.append(row.decode(errors="replace").strip())
    t=threading.Thread(target=readlog,daemon=True)
    t.start()
    rows=[]
    try:
        print(backend,'loopback',port,'pid',p.pid,flush=True,file=sys.stderr)
        with httpx.Client(base_url='http://127.0.0.1:'+str(port),trust_env=False,timeout=45) as client:
            for i in range(250):
                if p.poll() is not None: raise RuntimeError('Worker exited during load')
                guard(560)
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.10): break
                except OSError: time.sleep(.12)
            else: raise RuntimeError('Worker failed to bind')
            if backend=='cpu' and not any(re.search(r'use gpu\s*=\s*0',s) for s in log): raise ValueError(log)
            if backend=='gpu' and not any('using CUDA0 backend' in s for s in log): raise ValueError(log)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                for i,clip in enumerate([clips[0]]+clips*rounds):
                    guard(560)
                    future=pool.submit(timed_request,client,clip)
                    try:
                        while not future.done():
                            time.sleep(.28)
                            guard(560)
                        row=future.result()
                    except BaseException:
                        p.terminate()
                        raise
                    print(backend,i,row['clip'],row['seconds'],memory(),flush=True,file=sys.stderr)
                    if i: rows.append(row)
    finally:
        if p.poll() is None: p.terminate()
        try: p.wait(4)
        except subprocess.TimeoutExpired: p.kill(); p.wait()
        t.join(1)
    return dict(backend=backend,verified=log[:3],measurements=rows,median_seconds=statistics.median(r['seconds'] for r in rows))

def main():
    signal.signal(signal.SIGHUP,lambda *_:sys.exit(1))
    clips=decode(json.load(sys.stdin))
    guard(1536)
    results=dict(timestamp=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                 device='Jetson Orin NX',model='Whisper small multilingual',engine='whisper.cpp v1.8.2',
                 threads=2,warmups_per_backend=1,warmup=clips[0][0],repeats=3,
                 fixtures=[dict(clip=n,language=l,duration=s,wav_sha256=digest(b)) for n,l,b,s in clips])
    for backend in ('cpu','gpu'):
        results[backend]=run(backend,clips,results['repeats'])
        time.sleep(1)
    results['ratio_of_medians']=results['cpu']['median_seconds']/results['gpu']['median_seconds']
    results['same_transcripts']=all(a['text_sha256']==b['text_sha256'] for a,b in zip(results['cpu']['measurements'],results['gpu']['measurements']))
    print(json.dumps(results,indent=2))

if __name__=='__main__': main()
