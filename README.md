<p align="center">
  <img src="assets/smoke-code-icon.png" alt="Smoke Code Icon" width="160" />
</p>

<h1 align="center">🥷💨 Smoke Code</h1>

<p align="center">
  <strong>Next-Gen AI Code Reviewer, Blast-Radius Analyzer & Autonomous Self-Healing Agent</strong><br/>
  <em>Everything CodeRabbit does — plus verified auto-fixes, cross-file blast-radius analysis, and runnable unit test generation.</em>
</p>

<p align="center">
  <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/License-MIT-green.svg?style=for-the-badge" alt="License: MIT" /></a>
  <a href="https://github.com/shubhransh-gupta/SmokeCode"><img src="https://img.shields.io/badge/CLI-smoke--code-00f5d4?style=for-the-badge" alt="Smoke Code CLI" /></a>
</p>

---

## 🔥 Why Smoke Code > CodeRabbit

CodeRabbit stops at **comments**. **Smoke Code** reviews your PRs with the same rich walkthroughs and inline suggestions — and then goes a step further by **verifying fixes against your real test suite**:

| Capability | CodeRabbit | Smoke Code |
| :--- | :---: | :---: |
| **PR Walkthrough & File-by-File Table** | ✅ | ✅ |
| **Mermaid Sequence / Flow Diagrams** | ✅ | ✅ |
| **Inline Comments + One-Click ```` ```suggestion ```` Blocks** | ✅ | ✅ |
| **`.smokecode.yaml` (and `.coderabbit.yaml`) Repo Config** | ✅ | ✅ |
| **Interactive PR Commands (`/smoke review`, `/smoke explain`, `/smoke learn`)** | ✅ | ✅ |
| **Incremental Review Deduplication** | ✅ | ✅ |
| **Deterministic AST & Secret Leak Pre-Scan** | Partial | ✅ |
| **Cross-File Blast Radius & Downstream Caller Analysis** | ❌ | ✅ |
| **Multi-Perspective Deep Review (`--deep`: Security + Perf passes)** | ❌ | ✅ |
| **Line-Number Verification Guardrail (Zero Hallucinated Lines)** | ❌ | ✅ |
| **Verified Auto-Fix (`smoke-code review --fix` / `heal`)** | ❌ | ✅ |
| **Runnable Unit Test Generation & Execution (`smoke-code test-gen`)** | ❌ | ✅ |
| **100% BYOK & Local Ollama Support (Open Source)** | ❌ | ✅ |
| **Repo-Wide Symbol RAG (External Definitions)** | ✅ | ✅ |
| **Map-Reduce Large PR Chunking** | ✅ | ✅ |
| **Polyglot Linter Hub (`ruff`, `bandit`, `eslint`, `semgrep`)** | ✅ | ✅ |
| **Linked Issue Spec Verification & Coverage Gate** | Partial | ✅ |
| **GitHub App Webhook Server & Built-in IDE MCP Server** | Partial | ✅ |
| **Multi-Forge Native (GitHub, GitLab, Bitbucket) + SARIF 2.1.0** | Partial | ✅ |
| **Ephemeral Sandbox Adversarial Bug Prover (`--sandbox`)** | ❌ | ✅ |
| **Live LSP Compiler Diagnostics + 15+ Language Polyglot AST** | Partial | ✅ |
| **Local Git Hooks (`install-hooks`) & Universal Dockerfile** | ❌ | ✅ |

---

## 🌐 Universal Model Support (Bring Your Own Key)

| Provider | Supported Models | Environment Variable |
| :--- | :--- | :--- |
| **Google Gemini** | `gemini-2.5-flash`, `gemini-2.5-pro` | `export GEMINI_API_KEY="..."` |
| **Anthropic Claude** | `claude-3-5-sonnet-20241022`, `claude-3-7-sonnet` | `export ANTHROPIC_API_KEY="..."` |
| **OpenAI** | `gpt-4o`, `gpt-4o-mini`, `o1`, `o3-mini` | `export OPENAI_API_KEY="..."` |
| **DeepSeek** | `deepseek-chat`, `deepseek-reasoner` | `export DEEPSEEK_API_KEY="..."` |
| **NVIDIA Nemotron** | `nvidia/nemotron-4-340b-instruct` | `export NVIDIA_API_KEY="..."` |
| **OpenRouter** | 200+ models across all labs | `export OPENROUTER_API_KEY="..."` |
| **Local / Self-Hosted** | Ollama (`qwen2.5-coder`, `llama3.2`), vLLM | `--base-url http://localhost:11434/v1` |

---

## 🚀 Quick Start

### 1. Install
```bash
pip install -e .
```

### 2. Initialize Repo Config
```bash
smoke-code init
```
Creates `.smokecode.yaml` (also supports existing `.coderabbit.yaml` files!).

### 3. Local Pre-Push AI Review (with Verified Auto-Fix!)
```bash
# Review uncommitted or branch changes
smoke-code review --base main

# Deep multi-perspective review (Security + Performance + Correctness)
smoke-code review --base main --deep

# Review AND auto-fix findings, then run tests to verify!
smoke-code review --base main --fix
```

### 4. Generate & Verify Unit Tests for Changed Code
```bash
smoke-code test-gen --base main
```

### 5. Autonomous Test-Driven Bug Healing
```bash
smoke-code heal "Fix failing authentication token refresh in auth.py"
```

---

## 🤖 GitHub Actions PR Reviewer Setup

Add `.github/workflows/smoke-code-review.yml` to any repository:

```yaml
name: Smoke Code AI PR Review

on:
  pull_request:
    types: [opened, synchronize, reopened]
  issue_comment:
    types: [created]

jobs:
  smoke-code-review:
    if: |
      github.event_name == 'pull_request' ||
      (github.event_name == 'issue_comment' && github.event.issue.pull_request && (contains(github.event.comment.body, '/smoke') || contains(github.event.comment.body, '@smoke-code')))
    runs-on: ubuntu-latest
    permissions:
      contents: read
      pull-requests: write
      issues: write

    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - uses: shubhransh-gupta/SmokeCode@v3
        with:
          mode: 'pr'
          api-key: ${{ secrets.GEMINI_API_KEY }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
          app-id: ${{ secrets.SMOKECODE_APP_ID }}           # Optional: post as smoke-code[bot]
          app-private-key: ${{ secrets.SMOKECODE_APP_PRIVATE_KEY }}
          provider: 'gemini'
          deep: 'true'
```

### Posting All Comments & Suggestions as `smoke-code[bot]`
By default, GitHub's `GITHUB_TOKEN` attributes all comments to `github-actions[bot]`. To have **all PR summaries, inline comments, and suggestions posted by `SmokeCode` (`smoke-code[bot]`)**:
1. Create a **GitHub App** named **Smoke Code** (upload `assets/smoke-code-icon.png` as the App avatar) with `Pull requests: Read & write`, `Issues: Read & write`, and `Checks: Read & write`.
2. Either:
   - **GitHub Actions**: Add `SMOKECODE_APP_ID` and `SMOKECODE_APP_PRIVATE_KEY` to repo/org secrets and pass `app-id` + `app-private-key` (as shown above), **or**
   - **Hosted Webhook Server**: Run `smoke-code serve` with `SMOKECODE_APP_ID`, `SMOKECODE_APP_PRIVATE_KEY`, and `GITHUB_WEBHOOK_SECRET` — any repo that installs the Smoke Code App automatically receives reviews from `smoke-code[bot]` with zero workflow file needed!

### Interactive PR Commands
Comment on any Pull Request:
- `/smoke review` — Re-run full PR walkthrough & inline review
- `/smoke explain <question>` — Ask Smoke Code about the PR or a specific change
- `/smoke test` — Generate unit tests for the PR diff and verify them
- `/smoke learn <rule>` — Persist a team preference into `.smokecode/learnings.json`

---

## 🧪 Running Tests
```bash
pytest
```
