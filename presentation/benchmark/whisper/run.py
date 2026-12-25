"""Usage: run.py DIR > results.json. Supply only synthetic 16 kHz mono 16-bit WAVs."""
import json,base64,subprocess,sys,shlex
from pathlib import Path
directory=Path(sys.argv[1])
fixtures={k:base64.b64encode((directory/(k+'.wav')).read_bytes()).decode() for k in ('next','proposal','edit','create','chinese')}
code=Path(__file__).with_name('measure.py').read_text()
subprocess.run(['ssh','-T','-o','ConnectTimeout=6','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ClearAllForwardings=yes','meridian-edge','exec ~/meridian/.conda-env/bin/python -B -c '+shlex.quote(code)],input=json.dumps(fixtures).encode(),check=True)
