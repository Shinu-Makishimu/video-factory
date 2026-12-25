# Reference implementation and model terms

Reviewed [Crisálida Studio at 1227ffc](https://github.com/Arturogpj/crisalida-studio/tree/1227ffc476bbdb7078dc8dd0d6ef2c233b2b59cc). Adapted these techniques within the existing CLI.

- grade/masks.py, grade/mattes.py and grade/presets/masks.json informed seeded streaming, bidirectional masks, box indexing and shot-wide depth scaling. Used the installed SAM 3.1 API.
- hub/gpu.py informed bounded GPU use. The factory retains its lock and short-lived workers.
- refine/area_refine.py, refine/runner.py and grade/media.py informed moving crops, geometric registration and soft compositing.
- grade/runner.py, grade/media.py and grade/presets/regrade.json informed the edited-still guide, frame arithmetic and temporal statistics. No upstream download manager, GUI, universal delay or decoder hook was imported.

## Separate model review

The MIT notice below covers the reference code. Model terms are separate. No weights are redistributed. Review deployment rights for the exact local files.

- [SAM 3.1](https://huggingface.co/facebook/sam3.1) lists a custom license.
- [MatAnyone](https://github.com/pq-yang/MatAnyone#license) identifies NTU S-Lab License 1.0.
- [Depth Anything V2](https://github.com/DepthAnything/Depth-Anything-V2#license) Large uses CC BY-NC 4.0. Small's Apache terms do not cover Large.
- [LTX 2.5](https://huggingface.co/Lightricks/LTX-2.5) and [Ripple](https://huggingface.co/WepeNerd/LTX-Ripple) list community licenses. Check the base and adapter agreements separately.

## Upstream notice

MIT License

Copyright (c) 2026 Crisálida Pictures

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
