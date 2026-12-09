# コントリビューションガイド / Contributing

Motto Studio への貢献を歓迎します。

## 開発の始め方

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest pyflakes
python -m pytest -q          # API には送りません（疑似の送り先で確かめます）
python -m motto_studio serve --mock
```

## 進め方

1. 大きな変更の前に Issue で相談してください（小さな修正はそのまま PR で OK です）
2. リポジトリを fork して、トピックブランチで作業してください
3. Pull Request を作成し、テンプレートに沿って変更内容を書いてください
4. CI が通ること、レビューで承認されることがマージの条件です

## お願い

- API キー、個人情報、社内情報をコミットしないでください。`.env` は `.gitignore` 済みです
- 新しい依存ライブラリを追加する場合は、ライセンスを PR に書いてください
- Issue・PR は日本語でも英語でも大丈夫です

## ライセンス

コントリビュートされたコードは、このリポジトリの [LICENSE](LICENSE) で公開されることに同意したものとみなします。

---

## How to contribute

1. Open an issue before large changes (small fixes can go straight to a PR)
2. Fork the repository and work on a topic branch
3. Open a pull request and fill in the template
4. CI must pass and a maintainer must approve before merge

Never commit API keys, personal data, or private information. Issues and PRs are welcome in Japanese or English.
By contributing, you agree that your contributions are licensed under the repository's [LICENSE](LICENSE).
