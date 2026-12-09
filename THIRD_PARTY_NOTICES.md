# Third-party notices / サードパーティのファイル

Motto Studio 本体は Apache-2.0 です。次のファイルは、それぞれのライセンスで同梱しています。
Motto Studio itself is licensed under Apache-2.0. The files below are bundled under their own licenses.

| ファイル / Files | 元 / Upstream | ライセンス / License | 全文 / Full text |
|---|---|---|---|
| `static/vendor/react.js`、`react-jsx-runtime.js` | react 18.3.1 | MIT | [static/vendor/LICENSES.md](static/vendor/LICENSES.md) |
| `static/vendor/react-dom.js`、`react-dom-client.js` | react-dom 18.3.1 | MIT | [static/vendor/LICENSES.md](static/vendor/LICENSES.md) |
| `static/vendor/xyflow-react.js`、`xyflow.css` | @xyflow/react 12.3.6 | MIT | [static/vendor/LICENSES.md](static/vendor/LICENSES.md) |
| `static/vendor/htm.js` | htm 3.1.1 | Apache-2.0 | [static/vendor/LICENSES.md](static/vendor/LICENSES.md) |
| `static/vendor/three/` | three.js 0.160.0（OrbitControls・TransformControls を含む） | MIT | [static/vendor/LICENSES.md](static/vendor/LICENSES.md) |
| `static/index.html`、`static/v2/icons.css` のアイコン | [Lucide](https://lucide.dev)（lucide-static） | ISC（Feather 由来のアイコンは MIT） | 下記 / below |
| `motto_studio/data/face_detection_yunet_2023mar.onnx` | [OpenCV Zoo](https://github.com/opencv/opencv_zoo) の YuNet | MIT | 下記 / below |
| `rules/external/screenwriting.md` | [jtydhr88/screenwriting-skills](https://github.com/jtydhr88/screenwriting-skills) | MIT | ファイルの末尾 / end of the file |
| `templates/frameworks/drama-skills_v1.6/` | [zenstory-ai/drama-skills](https://github.com/zenstory-ai/drama-skills) v0.13.0 を日本語に訳して改変 / translated and adapted | MIT | `framework.json` の `source` |

効果音（`motto_studio/endcards/*.wav`、`motto_studio/se/swish.wav`）は、`tools/make_sounds.py` と `tools/make_cutin_sound.py` で合成したもので、外部の音源は使っていません。
The sound effects are synthesized by the scripts in `tools/` and contain no third-party audio.

## Lucide (ISC License)

```
ISC License

Copyright (c) 2026 Lucide Icons and Contributors

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

### Feather 由来のアイコン / Icons derived from Feather (MIT)

```
The MIT License (MIT)

Copyright (c) 2013-present Cole Bemis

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
```

## YuNet (MIT License)

出典 / Source: https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet

```
MIT License

Copyright (c) 2020 Shiqi Yu <shiqi.yu@gmail.com>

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
```
