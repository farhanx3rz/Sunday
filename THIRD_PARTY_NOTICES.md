# Third-Party Open Source Software Notices

Sunday is distributed under the **MIT License** (see [LICENSE](./LICENSE)). All third-party dependencies, absorbed helpers, and reference projects audited in `third_party/` use permissive licenses (**MIT**, **Apache-2.0**, or **BSD-3-Clause**) — **zero GPL or AGPL code is absorbed or distributed**, ensuring full compatibility with MIT distribution. In accordance with Sunday Core principles, external control loops, autonomous agent runtimes, and telemetry systems are stripped.

---

## Audit Summary (`third_party/` & `third_party/licenses/`)

| Project | License | Pinned Commit / Version | License File | Provenance & Decision | Notes |
|---|---|---|---|---|---|
| **OpenJarvis** | Apache-2.0 | `a4aa0271dd1479ef547d24cf69a62e0e8307d22c` | `third_party/licenses/LICENSE-OpenJarvis.txt` | Selectively Adapted (`open-jarvis/OpenJarvis`) | Standardized ProviderAdapter & ModelCatalog patterns. |
| **Browser Use** | MIT | `b02c52253739c013df55ca1a3dadb92fb239493d` | `third_party/licenses/LICENSE-BrowserUse.txt` | Selective Helpers (`browser-use/browser-use`) | Visible DOM indexing & hidden-node pruning in `pc-worker/browser/dom.py`. |
| **Stagehand** | MIT | `ab15743ddfda308c6d01790affee37783add084b` | `third_party/licenses/LICENSE-Stagehand.txt` | Selective Helpers (`browserbase/stagehand`) | Transition checks & extraction schemas. |
| **Playwright Python** | Apache-2.0 | `de03c865f5738c2291a6a58c8b5c20346d8e70f2` (`1.65.2`) | `third_party/licenses/LICENSE-Playwright.txt` | Adopted Adapter (`microsoft/playwright-python`) | Chromium browser automation behind PC Worker & `BrowserNetworkGuard`. |
| **pywinauto** | BSD-3-Clause | `46b1b0ae8b6cc1a5cb066ada7f88e44677231a47` (`0.6.9`) | `third_party/licenses/LICENSE-Pywinauto.txt` | Adopted Adapter (`pywinauto/pywinauto`) | Interactive Windows UIA/Win32 automation. |
| **Microsoft UFO** | MIT | `eae3c0a8d168c47cb10df0652e293e092eda1078` | `third_party/licenses/LICENSE-UFO.txt` | Selective Helpers (`microsoft/UFO`) | UIA `BackendFactory` & control state diffing in `pc-worker/windows/`. |
| **python-mss** | MIT | `4a503f4def30b71a5ba4b51f3aad7f9bbfe9bcec` (`10.2.0`) | `third_party/licenses/LICENSE-PythonMSS.txt` | Adopted Adapter (`BoboTiG/python-mss`) | Multi-monitor local screen capture. |
| **RapidOCR** | Apache-2.0 | `2e44a297bc47b23f3d55e76d092431c484d56c76` (`1.4.4`) | `third_party/licenses/LICENSE-RapidOCR.txt` | Adopted Adapter (`RapidAI/RapidOCR`) | Local offline ONNXRuntime OCR. |
| **UI-TARS** | Apache-2.0 | `582f3a7ea5d285ee8ed9e2e84048d1ab01453c49` | `third_party/licenses/LICENSE-UITARS.txt` | Selective Helpers (`bytedance/UI-TARS`) | Ported `smart_resize` & coordinate parsing into `sunday/vision/`. |
| **GUI-Actor** | MIT | `23f27214d5043bc79dce3523af030364aadc4a0e` | `third_party/licenses/LICENSE-GUIActor.txt` | Selective Helpers (`microsoft/GUI-Actor`) | Pure-Python `do_boxes_overlap` & overlay helpers; `third_party/GUI-Actor`. |
| **Microsoft MarkItDown** | MIT | `5205b3301b1d1bb30cb603db356cb78ae1160bd7` (`0.1.9`) | `third_party/licenses/LICENSE-MarkItDown.txt` | Adopted Adapter (`microsoft/markitdown`) | Document-to-Markdown normalization (`enable_plugins=False`). |
| **Mem0** | Apache-2.0 | `f1791daa86d469249c9b002f62644d58a1eb96a0` | `third_party/licenses/LICENSE-Mem0.txt` | Evaluated (`mem0ai/mem0`) | Memory schema concepts evaluated. |
| **Letta** | Apache-2.0 | `8816d3a8516893bfdc0fa14bfb1235226012e295` | `third_party/licenses/LICENSE-Letta.txt` | Evaluated (`letta-ai/letta`) | Hierarchical context-paging concepts evaluated. |
| **Cognee** | Apache-2.0 | Upstream Reference | `third_party/licenses/LICENSE-Cognee.txt` | Evaluated Reference (`topoteretes/cognee`) | Graph/entity synthesis concepts evaluated. |
| **Graphiti** | Apache-2.0 | Upstream Reference | `third_party/licenses/LICENSE-Graphiti.txt` | Evaluated Reference (`getzep/graphiti`) | Temporal knowledge-graph concepts evaluated. |
| **Hermes Agent** | MIT | Upstream Reference | `third_party/licenses/LICENSE-HermesAgent.txt` | Evaluated Reference (`NousResearch/hermes-agent`) | Working-memory block naming evaluated. |
| **Hindsight** | MIT | Upstream Reference | `third_party/licenses/LICENSE-Hindsight.txt` | Evaluated Reference (`vectorize-io/hindsight`) | Memory evaluation patterns reviewed. |
| **gemini-web2api** | MIT | Copyright (c) 2026 Ikhsan Satriadi | `third_party/gemini-web2api/LICENSE` | Optional External Bridge (`third_party/gemini-web2api/`) | Prebuilt `.exe` excluded from git; source/config kept MIT-compatible. |
| **Nanobot** | Apache-2.0 | `95eaf9ff183cba37e5b32d3594bc696d55ce537c` | — | Do Not Absorb | Rejected; Sunday Orchestrator used instead. |
| **OpenHands** | MIT | `c945e3a9b78b54fdd92d0ad1ffeda43086189ed2` | — | Do Not Absorb | Rejected autonomous runtime. |
| **Windows-MCP** | MIT | *UNVERIFIED* | — | Do Not Absorb | Unverifiable provenance; rejected. |

---

## Licenses

### Apache License 2.0 (OpenJarvis, Nanobot, Mem0, Letta, Playwright Python, RapidOCR, UI-TARS)
Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the License. You may obtain a copy of the License at:
http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific language governing permissions and limitations under the License.

### MIT License (Browser Use, Stagehand, OpenHands, Microsoft UFO, python-mss, GUI-Actor, Microsoft MarkItDown)
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

### BSD 3-Clause License (pywinauto)
Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
