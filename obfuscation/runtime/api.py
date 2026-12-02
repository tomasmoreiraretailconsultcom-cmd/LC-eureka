"""Standalone FastAPI inference service backed by the ONNX LSTM engine."""

import os
from pathlib import Path
import sys
from typing import Optional
from fastapi import FastAPI
from fastapi.responses import JSONResponse
import uvicorn

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from obfuscation.common.schemas import ForecastResponse, LifecycleDataRequest
from obfuscation.runtime.engine import LifecycleEngine

app = FastAPI(title="Lifecycle Inference API", version="1.0")
_engine: Optional[LifecycleEngine] = None


def get_engine() -> LifecycleEngine:
    """Lazily initialize the ONNX engine from environment variables."""
    global _engine
    if _engine is None:
        _engine = LifecycleEngine(
            model_path=os.environ.get("LC_ONNX_PATH", "obfuscation/artifacts/lifecycle_lstm.onnx"),
            catalog_path=os.environ.get("LC_CATALOG_PATH", "obfuscation/artifacts/catalog.json"),
        )
    return _engine


@app.get("/health")
def health():
    return {"status": "ok", "service": "lifecycle-inference"}


@app.get("/catalog")
def get_catalog():
    return get_engine().catalog.to_dict()


@app.get("/presets")
def get_presets():
    return {"fruits": get_engine().catalog.fruit_keys}


@app.post("/forecast", response_model=ForecastResponse)
def forecast(request: LifecycleDataRequest, client_id: str = "streamlit-ui", store_id: str = "store-1"):
    try:
        return get_engine().forecast(request, client_id=client_id, store_id=store_id)
    except RuntimeError as exc:
        if "busy" in str(exc).lower():
            return JSONResponse(status_code=429, content={"detail": "Inference busy"})
        return JSONResponse(status_code=500, content={"detail": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8182)
