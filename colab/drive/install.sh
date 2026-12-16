set -e
pip install -q chatterbox-tts kokoro-onnx faster-whisper ebooklib beautifulsoup4 lxml num2words openai wordfreq soundfile
# Colab's torchvision clashes with the torch Chatterbox pins; kokoro-onnx pulls the CPU onnxruntime
pip uninstall -y -q torchvision onnxruntime onnxruntime-gpu || true
pip install -q onnxruntime-gpu
cd /content
wget -q -nc https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
wget -q -nc https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
ls -la /content/kokoro-v1.0.onnx /content/voices-v1.0.bin
echo "Installed. Now: Runtime > Restart session, then run setup."
