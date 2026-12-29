"""Modal serverless GPU server running Ollama for Sunday's `my_gpu` online provider.

Serves `brutal-ai/qwen3.8-27b-abliterated:q4km` on an NVIDIA L4 GPU (with A10G fallback) with:
- Persistent Modal Volume so model weights download only once.
- Bearer token authentication read from a Modal Secret (`sunday-gpu-key`, key `PROXY_KEY`).
- OpenAI-compatible `/v1/models` and `/v1/chat/completions` (streaming & non-streaming).
- Scale-to-zero after 5 idle minutes (`scaledown_window=300`) and `max_containers=1`.
"""

import subprocess
import time
from typing import Optional

import modal

APP_NAME = "sunday-my-gpu"
MODEL_NAME = "brutal-ai/qwen3.8-27b-abliterated:q4km"
VOLUME_NAME = "sunday-ollama-models"
SECRET_NAME = "sunday-gpu-key"
OLLAMA_HOME = "/root/.ollama"
OLLAMA_URL = "http://127.0.0.1:11434"

app = modal.App(APP_NAME)

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("curl", "ca-certificates", "procps", "zstd")
    .run_commands("curl -fsSL https://ollama.com/install.sh | sh")
    .pip_install("fastapi[standard]>=0.115.0", "httpx>=0.27.0")
    .env(
        {
            "OLLAMA_HOST": "127.0.0.1:11434",
            "OLLAMA_MODELS": "/root/.ollama/models",
            "OLLAMA_KEEP_ALIVE": "5m",
        }
    )
)

volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
secret = modal.Secret.from_name(SECRET_NAME)


@app.cls(
    image=image,
    gpu=["L4", "A10G"],
    volumes={OLLAMA_HOME: volume},
    secrets=[secret],
    min_containers=0,
    max_containers=1,
    scaledown_window=300,
    timeout=900,
)
@modal.concurrent(max_inputs=4)
class ModelServer:
    """On-demand Ollama inference container with persistent weights and Bearer auth."""

    _proc: Optional[subprocess.Popen] = None

    @modal.enter()
    def start_ollama(self) -> None:
        """Start `ollama serve`, wait for readiness, and pull the model once into the Volume."""
        import urllib.request

        print("Starting ollama serve...", flush=True)
        volume.reload()
        self._proc = subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        deadline = time.monotonic() + 60.0
        ready = False
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2.0) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.5)

        if not ready:
            raise RuntimeError("Ollama daemon did not become ready within 60 seconds.")

        import json

        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=10.0) as resp:
            tags_data = json.loads(resp.read().decode("utf-8"))

        existing_models = {
            item.get("name") or item.get("model")
            for item in (tags_data.get("models") or [])
            if isinstance(item, dict)
        }
        print(f"Existing models in volume: {sorted(existing_models)}", flush=True)
        if MODEL_NAME not in existing_models:
            print(f"Pulling {MODEL_NAME} into Modal Volume '{VOLUME_NAME}'...", flush=True)
            subprocess.run(["ollama", "pull", MODEL_NAME], check=True)
            print("Pull complete. Committing Modal Volume...", flush=True)
            volume.commit()
            print("Volume commit complete.", flush=True)

    @modal.exit()
    def stop_ollama(self) -> None:
        """Terminate the Ollama background daemon cleanly on container shutdown."""
        if self._proc is None:
            return
        try:
            self._proc.terminate()
            self._proc.wait(timeout=10)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass

    @modal.method()
    def ensure_model_cached(self) -> str:
        """Warm the container and verify the model is cached in the persistent Volume."""
        return MODEL_NAME

    @modal.asgi_app()
    def serve(self):
        """Expose authenticated OpenAI-compatible `/v1/models` and `/v1/chat/completions`."""
        import hmac
        import os

        import httpx
        from fastapi import FastAPI, Header, HTTPException, Request
        from fastapi.responses import JSONResponse, StreamingResponse

        web_app = FastAPI(title="Sunday My GPU (Ollama on Modal)")

        def _require_bearer(authorization: Optional[str]) -> None:
            expected = os.environ.get("PROXY_KEY", "").strip()
            if not expected:
                raise HTTPException(
                    status_code=500,
                    detail="Server API key secret is not configured.",
                )
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(status_code=401, detail="Missing Bearer token.")
            provided = authorization[7:].strip()
            if not provided or not hmac.compare_digest(provided, expected):
                raise HTTPException(status_code=401, detail="Invalid API key.")

        @web_app.get("/v1/models")
        async def list_models(authorization: Optional[str] = Header(default=None)):
            _require_bearer(authorization)
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(f"{OLLAMA_URL}/v1/models")
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("data"):
                        return JSONResponse(content=data)
            return JSONResponse(
                content={
                    "object": "list",
                    "data": [
                        {
                            "id": MODEL_NAME,
                            "object": "model",
                            "owned_by": "ollama",
                        }
                    ],
                }
            )

        @web_app.post("/v1/chat/completions")
        async def chat_completions(
            request: Request,
            authorization: Optional[str] = Header(default=None),
        ):
            _require_bearer(authorization)
            body = await request.json()
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Request body must be a JSON object.")
            if not body.get("model"):
                body["model"] = MODEL_NAME
            body.setdefault("reasoning_effort", "none")

            if body.get("stream"):
                timeout = httpx.Timeout(600.0, connect=10.0)

                async def _event_stream():
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        async with client.stream(
                            "POST",
                            f"{OLLAMA_URL}/v1/chat/completions",
                            json=body,
                        ) as upstream:
                            if upstream.status_code >= 400:
                                err_body = await upstream.aread()
                                raise HTTPException(
                                    status_code=upstream.status_code,
                                    detail=err_body.decode("utf-8", errors="replace"),
                                )
                            async for chunk in upstream.aiter_bytes():
                                if chunk:
                                    yield chunk

                return StreamingResponse(
                    _event_stream(),
                    media_type="text/event-stream",
                    headers={
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                )

            async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0)) as client:
                upstream = await client.post(
                    f"{OLLAMA_URL}/v1/chat/completions",
                    json=body,
                )
                return JSONResponse(
                    status_code=upstream.status_code,
                    content=upstream.json(),
                )

        return web_app


@app.function(
    image=image,
    volumes={OLLAMA_HOME: volume},
    timeout=1200,
)
def preload_model_cpu() -> str:
    """Download the model into the persistent Modal Volume on CPU (no GPU cost or queue)."""
    import json
    import urllib.request

    print("Starting CPU-only ollama serve for preload...", flush=True)
    volume.reload()
    proc = subprocess.Popen(
        ["ollama", "serve"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60.0
        ready = False
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2.0) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.5)
        if not ready:
            raise RuntimeError("Ollama daemon did not become ready within 60 seconds.")

        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=10.0) as resp:
            tags_data = json.loads(resp.read().decode("utf-8"))
        existing_models = {
            item.get("name") or item.get("model")
            for item in (tags_data.get("models") or [])
            if isinstance(item, dict)
        }
        print(f"Existing models in volume: {sorted(existing_models)}", flush=True)
        if MODEL_NAME not in existing_models:
            print(f"Pulling {MODEL_NAME} into Modal Volume '{VOLUME_NAME}' (CPU)...", flush=True)
            subprocess.run(["ollama", "pull", MODEL_NAME], check=True)
            print("Pull complete. Committing Modal Volume...", flush=True)
            volume.commit()
            print("Volume commit complete.", flush=True)
        else:
            print(f"Model {MODEL_NAME} already cached in Volume.", flush=True)
        return MODEL_NAME
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


@app.local_entrypoint()
def preload() -> None:
    """Pre-pull the model into the Modal Volume on CPU without using a GPU."""
    model = preload_model_cpu.remote()
    print(f"Model cached in Modal Volume '{VOLUME_NAME}': {model}")
