
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from transformers import AutoProcessor, MusicgenForConditionalGeneration
import torch
import soundfile as sf
import os
import uuid
import numpy as np
import gc
import threading
import traceback

# =========================================================
# Flask App
# =========================================================

app = Flask(__name__)
CORS(app)

# Limit incoming request size
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024

# Prevent simultaneous MusicGen generation requests
generation_lock = threading.Lock()


# =========================================================
# Device Configuration
# =========================================================

DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

print("\n" + "=" * 60)
print("AI MUSIC COMPOSER - MuseAI")
print("=" * 60)

print(f"Device: {DEVICE}")

if DEVICE == "cuda":
    print(f"GPU: {torch.cuda.get_device_name(0)}")
    print(f"CUDA: {torch.version.cuda}")

    torch.backends.cudnn.benchmark = False
    torch.backends.cuda.matmul.allow_tf32 = True
else:
    print("Using CPU")

print("=" * 60)


# =========================================================
# Load MusicGen Model
# =========================================================

print("\nLoading MusicGen model...")

MODEL_NAME = "facebook/musicgen-small"

processor = AutoProcessor.from_pretrained(MODEL_NAME)

if DEVICE == "cuda":
    model = MusicgenForConditionalGeneration.from_pretrained(
        MODEL_NAME,
        torch_dtype=torch.float16,
        low_cpu_mem_usage=True
    )
else:
    model = MusicgenForConditionalGeneration.from_pretrained(
        MODEL_NAME,
        low_cpu_mem_usage=True
    )

model = model.to(DEVICE)
model.eval()

print("MusicGen model loaded successfully!")


# =========================================================
# Output Directory
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

OUTPUT_DIR = os.path.join(BASE_DIR, "generated_music")

os.makedirs(OUTPUT_DIR, exist_ok=True)


# =========================================================
# Generate Music
# =========================================================

@app.route("/generate", methods=["POST"])
def generate_music():

    if not generation_lock.acquire(blocking=False):
        return jsonify({
            "success": False,
            "error": "Music generation is already in progress. Please wait."
        }), 429

    inputs = None
    audio_values = None
    audio = None

    try:

        data = request.get_json(silent=True) or {}

        prompt = data.get("prompt", "")

        if not isinstance(prompt, str):
            return jsonify({
                "success": False,
                "error": "Prompt must be text."
            }), 400

        prompt = prompt.strip()

        if not prompt:
            return jsonify({
                "success": False,
                "error": "Please provide a music prompt."
            }), 400

        if len(prompt) > 500:
            return jsonify({
                "success": False,
                "error": "Prompt must be under 500 characters."
            }), 400

        print("\n" + "=" * 60)
        print("GENERATING MUSIC")
        print("=" * 60)

        print(f"Prompt: {prompt}")

        # -------------------------------------------------
        # Enhance Prompt
        # -------------------------------------------------

        enhanced_prompt = (
            "A beautiful, melodic and emotionally expressive "
            "musical composition. "
            "Clear memorable melody, pleasant harmony, "
            "smooth transitions, balanced instrumentation, "
            "natural musical phrasing and polished production. "
            + prompt
        )

        # -------------------------------------------------
        # Process Prompt
        # -------------------------------------------------

        inputs = processor(
            text=[enhanced_prompt],
            padding=True,
            return_tensors="pt"
        )

        inputs = {
            key: value.to(DEVICE)
            if isinstance(value, torch.Tensor)
            else value
            for key, value in inputs.items()
        }

        # -------------------------------------------------
        # GPU Memory Information
        # -------------------------------------------------

        if DEVICE == "cuda":

            torch.cuda.empty_cache()

            allocated = torch.cuda.memory_allocated() / (1024 ** 3)
            reserved = torch.cuda.memory_reserved() / (1024 ** 3)

            print(f"GPU allocated memory: {allocated:.2f} GB")
            print(f"GPU reserved memory: {reserved:.2f} GB")

        # -------------------------------------------------
        # Generate Audio
        # -------------------------------------------------

        print("Generating music...")

        with torch.inference_mode():

            audio_values = model.generate(
                **inputs,

                # Reduced generation workload
                max_new_tokens=512,

                do_sample=True,

                guidance_scale=3.0,

                temperature=0.9,

                top_k=150
            )

            if DEVICE == "cuda":
                torch.cuda.synchronize()

        print("Generation completed!")

        # -------------------------------------------------
        # Sample Rate
        # -------------------------------------------------

        SAMPLE_RATE = int(
            model.config.audio_encoder.sampling_rate
        )

        print(f"Sample rate: {SAMPLE_RATE} Hz")

        # -------------------------------------------------
        # Convert Audio to CPU NumPy
        # -------------------------------------------------

        audio = (
            audio_values[0, 0]
            .float()
            .cpu()
            .numpy()
        )

        del audio_values
        audio_values = None

        del inputs
        inputs = None

        gc.collect()

        if DEVICE == "cuda":
            torch.cuda.empty_cache()

        original_duration = len(audio) / SAMPLE_RATE

        print(f"Generated duration: {original_duration:.2f} seconds")

        # -------------------------------------------------
        # Exact 20 Second Audio
        # -------------------------------------------------

        TARGET_DURATION = 20.0

        TARGET_SAMPLES = int(
            TARGET_DURATION * SAMPLE_RATE
        )

        if len(audio) > TARGET_SAMPLES:

            print("Trimming audio to 20 seconds...")

            audio = audio[:TARGET_SAMPLES]

        elif len(audio) < TARGET_SAMPLES:

            print("Padding audio to 20 seconds...")

            missing = TARGET_SAMPLES - len(audio)

            audio = np.pad(
                audio,
                (0, missing),
                mode="constant"
            )

        # -------------------------------------------------
        # Normalize Audio
        # -------------------------------------------------

        max_value = np.max(np.abs(audio))

        if max_value > 0:

            audio = (audio / max_value) * 0.95

        audio = audio.astype(np.float32)

        # -------------------------------------------------
        # Save WAV
        # -------------------------------------------------

        file_id = str(uuid.uuid4())[:8]

        filename = f"{file_id}.wav"

        file_path = os.path.join(
            OUTPUT_DIR,
            filename
        )

        sf.write(
            file_path,
            audio,
            SAMPLE_RATE,
            subtype="PCM_16"
        )

        # -------------------------------------------------
        # Verify WAV
        # -------------------------------------------------

        info = sf.info(file_path)

        final_duration = info.frames / info.samplerate

        print(f"Final duration: {final_duration:.2f} seconds")
        print(f"Saved file: {filename}")

        print("=" * 60)

        return jsonify({
            "success": True,
            "audio_url": f"generated_music/{filename}",
            "duration": round(final_duration, 6),
            "sample_rate": SAMPLE_RATE,
            "device": DEVICE
        })

    except torch.cuda.OutOfMemoryError:

        print("\nGPU OUT OF MEMORY")

        return jsonify({
            "success": False,
            "error": "GPU memory is insufficient. Close other GPU applications and try again."
        }), 500

    except Exception as e:

        print("\nERROR DURING MUSIC GENERATION")

        print(str(e))
        traceback.print_exc()

        return jsonify({
            "success": False,
            "error": str(e)
        }), 500

    finally:

        # -------------------------------------------------
        # Memory Cleanup
        # -------------------------------------------------

        if audio_values is not None:
            del audio_values

        if inputs is not None:
            del inputs

        if audio is not None:
            del audio

        gc.collect()

        if DEVICE == "cuda":
            torch.cuda.empty_cache()

        generation_lock.release()


# =========================================================
# Serve Generated Audio
# =========================================================

@app.route("/generated_music/<path:filename>")
def serve_music(filename):

    return send_from_directory(
        OUTPUT_DIR,
        filename
    )


# =========================================================
# Home Route
# =========================================================

@app.route("/")
def home():

    return "MuseAI Backend is Running Successfully!"


# =========================================================
# Health Check
# =========================================================

@app.route("/health")
def health():

    return jsonify({
        "status": "running",
        "device": DEVICE,
        "model": MODEL_NAME,
        "gpu": (
            torch.cuda.get_device_name(0)
            if DEVICE == "cuda"
            else "CPU"
        )
    })


# =========================================================
# Start Backend
# =========================================================

if __name__ == "__main__":

    print("\nStarting MuseAI Backend...")
    print("URL: http://127.0.0.1:5000")
    print("Ready!")

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=False,
        threaded=True
    )
