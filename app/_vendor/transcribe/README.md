# Vendored note engine

Spotify's Basic Pitch 0.4.0 with its ONNX model, and the four small packages it
imports. It makes the notes behind the guitar tab. Each is its PyPI wheel,
unpacked and unedited.

| Package | Version | Licence | Wheel sha256 |
|---|---|---|---|
| basic-pitch | 0.4.0 | Apache-2.0 | `738adb503aae7fdfc7d1e1511aa0ce35052315f260a19531ef4c356708425db0` |
| pretty-midi | 0.2.11.post0 | MIT | `a3e2321736245a9c92259716d85a4762f16b7bde2f591fb0dba95bdb6e793d8a` |
| mir-eval | 0.8.2 | MIT | `114cda33d8e17408c170598e0b36ed0d71ff4a2fee8eaf9e165b58ecf1c87170` |
| mido | 1.3.3 | MIT | `01033c9b10b049e4436fca2762194ca839b09a4334091dd3c34e7f4ae674fd8a` |
| importlib-resources | 7.1.0 | Apache-2.0 | `1bd7b48b4088eddb2cd16382150bb515af0bd2c70128194392725f82ad2c96a1` |

Left out: the TensorFlow, CoreML and TFLite copies of the model, pretty-midi's
soundfont, and importlib-resources' tests.

It is vendored because `pip install basic-pitch` pulls in TensorFlow. The ONNX
model needs only onnxruntime, librosa, numpy and scipy, which are already in
uv.lock, so no dependency changes.

Only `app/pipeline/guitar_worker.py`, a process of its own, puts this folder on
`sys.path`. The server never imports it. The licence texts are in each
`.dist-info` folder.
