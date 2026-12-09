# locales/ — 画面の文

| ファイル | 中身 | 使う所 |
|---|---|---|
| `ui.ja.json` | キー → 文 | 管理画面・アカウント・ログイン（`static/v2/`）。画面では `V2.t('キー')` |

画面は日本語だけです。直したら次を流して `static/v2/locales.js` を作り直します（このファイルは直接直さない）。

```bash
python tools/i18n_build.py
```

`tests/test_i18n.py` が、作ったファイルが `ui.ja.json` と合っているかを確かめます。
