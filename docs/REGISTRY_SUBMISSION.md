# Publishing to PyPI & Submitting to `deer-flow/deer-flow-registry`

## 1. Local Verification

```powershell
.\.venv\Scripts\ruff check .
.\.venv\Scripts\pytest -v
.\.venv\Scripts\python -m build
```

Verify the wheel includes `deerflow_extension_boost/deerflow-extension.json`:

```powershell
python -c "import zipfile, glob; z = zipfile.ZipFile(glob.glob('dist/*.whl')[0]); print([n for n in z.namelist() if 'deerflow-extension.json' in n])"
```

## 2. Publish to PyPI

```powershell
# Install twine in your venv or publish via PyPI Trusted Publishing (GitHub Actions OIDC)
pip install twine
twine upload dist/*
```

## 3. Submit Official Extension Proposal Issue

Open an issue at `bytedance/deer-flow` using the prepared text in [`docs/EXTENSION_PROPOSAL.md`](./EXTENSION_PROPOSAL.md):

```powershell
gh issue create --repo bytedance/deer-flow --title "[extension] deerflow-extension-boost — Structured 5-phase governance, write-gate middleware & independent critic review" --body-file docs/EXTENSION_PROPOSAL.md
```

## 4. Submit Entry to `deer-flow/deer-flow-registry`

Fork `https://github.com/deer-flow/deer-flow-registry` and add `catalog/extensions/jiuyueQ--deerflow-extension-boost.json`:

```json
{
  "id": "jiuyueQ/deerflow-extension-boost",
  "repository_url": "https://github.com/jiuyueQ/deerflow-extension-boost",
  "issues_url": "https://github.com/jiuyueQ/deerflow-extension-boost/issues",
  "distribution": {
    "type": "pypi",
    "package": "deerflow-extension-boost"
  },
  "documentation": {
    "manifest_path": "deerflow_extension_boost/deerflow-extension.json",
    "docs_url": "https://github.com/jiuyueQ/deerflow-extension-boost#readme"
  },
  "support": {
    "level": "community-listed",
    "maintainers": ["jiuyueQ"]
  }
}
```

Validate with `python scripts/build.py --validate` inside `deer-flow-registry` before opening the PR.
