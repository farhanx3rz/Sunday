"""Sunday local model benchmark utility.

Benchmarks local inference via Ollama for:
- Connectivity & discovery
- Latency (Time To First Token, total elapsed, tokens per second)
- General conversation
- Reasoning
- Coding
- Structured JSON output
- Streaming responsiveness
"""

import asyncio
import json
import time
from typing import Any, Dict, List, Optional
import httpx


async def benchmark_ollama(
    base_url: str = "http://127.0.0.1:11434",
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    results: Dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": base_url,
        "connected": False,
        "models_discovered": [],
        "benchmarks": {},
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        # 1. Connectivity & discovery
        try:
            t0 = time.perf_counter()
            resp = await client.get(f"{base_url}/api/tags")
            resp.raise_for_status()
            tags = resp.json()
            results["connected"] = True
            results["discovery_latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            results["models_discovered"] = [m.get("name") for m in tags.get("models", [])]
        except Exception as exc:
            results["error"] = f"Could not connect to Ollama at {base_url}: {exc}"
            return results

        if not results["models_discovered"]:
            results["error"] = "No models found in local Ollama daemon."
            return results

        target_model = model_name or results["models_discovered"][0]
        results["target_model"] = target_model

        # Extract model info
        for m in tags.get("models", []):
            if m.get("name") == target_model:
                results["model_metadata"] = {
                    "size_gb": round(m.get("size", 0) / (1024**3), 2),
                    "details": m.get("details", {}),
                    "capabilities": m.get("capabilities", []),
                }
                break

        # Helper for non-streaming generation
        async def run_prompt(test_key: str, prompt: str, max_tokens: int = 150) -> Dict[str, Any]:
            try:
                start = time.perf_counter()
                gen_resp = await client.post(
                    f"{base_url}/api/generate",
                    json={
                        "model": target_model,
                        "prompt": prompt,
                        "stream": False,
                        "options": {"num_predict": max_tokens, "temperature": 0.2},
                    },
                )
                gen_resp.raise_for_status()
                data = gen_resp.json()
                elapsed = time.perf_counter() - start
                response_text = data.get("response", "").strip()
                eval_count = data.get("eval_count", len(response_text.split()))
                tps = round(eval_count / elapsed, 2) if elapsed > 0 else 0.0

                return {
                    "success": True,
                    "elapsed_seconds": round(elapsed, 3),
                    "eval_count_tokens": eval_count,
                    "tokens_per_second": tps,
                    "response_preview": response_text[:200] + ("..." if len(response_text) > 200 else ""),
                }
            except Exception as e:
                return {"success": False, "error": str(e)}

        # Helper for streaming generation (TTFT)
        async def run_streaming(prompt: str) -> Dict[str, Any]:
            try:
                start = time.perf_counter()
                ttft: Optional[float] = None
                chunk_count = 0
                collected = []

                async with client.stream(
                    "POST",
                    f"{base_url}/api/generate",
                    json={
                        "model": target_model,
                        "prompt": prompt,
                        "stream": True,
                        "options": {"num_predict": 100, "temperature": 0.2},
                    },
                ) as stream_resp:
                    async for line in stream_resp.aiter_lines():
                        if not line:
                            continue
                        chunk = json.loads(line)
                        if ttft is None and chunk.get("response"):
                            ttft = time.perf_counter() - start
                        chunk_count += 1
                        collected.append(chunk.get("response", ""))
                        if chunk.get("done"):
                            break

                total_time = time.perf_counter() - start
                full_text = "".join(collected).strip()
                return {
                    "success": True,
                    "time_to_first_token_ms": round(ttft * 1000, 2) if ttft else None,
                    "total_streaming_time_seconds": round(total_time, 3),
                    "chunks_received": chunk_count,
                    "response_preview": full_text[:150] + ("..." if len(full_text) > 150 else ""),
                }
            except Exception as e:
                return {"success": False, "error": str(e)}

        # 2. General conversation benchmark
        results["benchmarks"]["general_conversation"] = await run_prompt(
            "general_conversation",
            "Explain the difference between synchronous and asynchronous execution in 2 sentences.",
            max_tokens=80,
        )

        # 3. Reasoning benchmark
        results["benchmarks"]["reasoning"] = await run_prompt(
            "reasoning",
            "If a train travels 60 miles in 45 minutes, what is its average speed in miles per hour? Explain step by step.",
            max_tokens=150,
        )

        # 4. Coding benchmark
        results["benchmarks"]["coding"] = await run_prompt(
            "coding",
            "Write a Python function `def is_prime(n: int) -> bool:` that returns True if n is prime and False otherwise. Include type annotations.",
            max_tokens=150,
        )

        # 5. Structured JSON benchmark
        results["benchmarks"]["structured_extraction"] = await run_prompt(
            "structured_extraction",
            "Extract the following into a valid JSON object with keys 'name', 'role', 'experience_years': 'Alice is a Senior Cloud Architect with 8 years of experience.' Output JSON only.",
            max_tokens=80,
        )

        # 6. Streaming responsiveness benchmark
        results["benchmarks"]["streaming_responsiveness"] = await run_streaming(
            "List 3 core design principles for fault-tolerant distributed systems."
        )

    return results


if __name__ == "__main__":
    res = asyncio.run(benchmark_ollama())
    print(json.dumps(res, indent=2))

