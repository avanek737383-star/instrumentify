"""Check the actual FFmpeg mix graph, including a lead shorter than the song."""
import ast
from pathlib import Path
import subprocess
import tempfile
import unittest
import numpy as np
import soundfile as sf


class CoverMixTests(unittest.TestCase):
    def test_ducking_level_and_backing_duration(self):
        tree = ast.parse(Path(__file__).with_name('engine.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'cover_mix_filter')
        ns = dict(Path=Path, np=np, sf=sf)
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'engine.py', 'exec'), ns)
        sr = 44100
        t = np.arange(sr * 4) / sr
        backing = np.column_stack([.3*np.sin(2*np.pi*220*t)]*2)
        lead = np.column_stack([.025*np.sin(2*np.pi*1000*t[:sr*3])]*2)
        lead[:sr] = 0
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sf.write(folder/'bg.wav', backing, sr)
            sf.write(folder/'lead.wav', lead, sr)
            graph = ns['cover_mix_filter'](folder/'lead.wav', 'anull')
            subprocess.run(['/opt/homebrew/bin/ffmpeg', '-v', 'error', '-y',
                            '-i', str(folder/'bg.wav'), '-i', str(folder/'lead.wav'),
                            '-filter_complex', graph, str(folder/'mix.wav')], check=True, timeout=20)
            result, rate = sf.read(folder/'mix.wav')
            self.assertEqual(rate, sr)
            self.assertEqual(len(result), len(backing))
            self.assertLessEqual(np.max(np.abs(result)), .961)
            # Fit the two distinct sine components away from attack/release.
            for start, has_lead in ((.4, False), (1.5, True), (3.6, False)):
                start = int(start*sr); stop = start+int(.2*sr)
                basis = np.column_stack([np.sin(2*np.pi*220*t[start:stop]),
                                         np.sin(2*np.pi*1000*t[start:stop])])
                bg_amp, lead_amp = np.linalg.lstsq(basis, result[start:stop, 0], rcond=None)[0]
                if has_lead:
                    self.assertLess(bg_amp, .20)
                    self.assertGreater(lead_amp, .10)
                else:
                    self.assertGreater(bg_amp, .22)


if __name__ == '__main__':
    unittest.main()
