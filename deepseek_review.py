from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from openai import OpenAI


ROOT = Path(__file__).resolve().parent
DEFAULT_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")


def read_env_value(key: str) -> str | None:
    value = os.getenv(key)
    if value:
        return value
    env_path = ROOT / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            return value.strip().strip('"').strip("'")
    return None


def load_signal(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Signal file not found: {path}. Run python3 run_strategy.py first.")
    return json.loads(path.read_text(encoding="utf-8"))


def build_prompt(signal: dict) -> str:
    return f"""
你是一名谨慎的 A 股量化策略研究员。请基于下面的本地策略信号，输出一份中文复盘。

要求：
1. 先判断今天策略应该空仓还是持有小市值候选。
2. 解释行业宽度和市值分组宽度分别说明了什么。
3. 如果有候选股，只做组合层面的风险提示，不给单票买卖建议。
4. 指出这个本地原型下一步最该补的回测/风控环节。
5. 不要承诺收益，不要说历史信号等于未来表现。

策略信号 JSON：
{json.dumps(signal, ensure_ascii=False, indent=2)}
""".strip()


def run_review(signal_path: Path, model: str) -> str:
    api_key = read_env_value("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("Missing DEEPSEEK_API_KEY. Put it in .env or export it in your shell.")

    signal = load_signal(signal_path)
    client = OpenAI(api_key=api_key, base_url="https://api.deepseek.com")
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "你是严谨、克制、重视回测偏差的量化研究员。"},
            {"role": "user", "content": build_prompt(signal)},
        ],
        temperature=0.2,
    )
    return response.choices[0].message.content or ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a DeepSeek review for the local strategy signal.")
    parser.add_argument("--signal", default=str(ROOT / "outputs" / "signal.json"))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--output", default=str(ROOT / "outputs" / "deepseek_review.md"))
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    text = run_review(Path(args.signal), args.model)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text, encoding="utf-8")
    print(f"Wrote: {output_path}")


if __name__ == "__main__":
    main()

