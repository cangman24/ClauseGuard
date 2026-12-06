"""List local model profiles or switch only the LLM settings in .env."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

MODEL_FIELDS = (
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_MODEL",
    "DEEPSEEK_MIN_JSON_TOKENS",
)


def model_values(path):
    values = dotenv_values(path)
    return {
        name: str(values.get(name) or ("0" if name.endswith("TOKENS") else ""))
        for name in MODEL_FIELDS
    }


def replace_model_fields(text, values):
    seen = set()
    lines = []
    for line in text.splitlines():
        match = re.match(r"\s*([A-Z_]+)\s*=", line)
        if match and match[1] in MODEL_FIELDS:
            name = match[1]
            if name not in seen:
                lines.append(name + "=" + json.dumps(values[name], ensure_ascii=False))
                seen.add(name)
        else:
            lines.append(line)
    lines.extend(
        name + "=" + json.dumps(values[name], ensure_ascii=False)
        for name in MODEL_FIELDS
        if name not in seen
    )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="模型配置切换；密钥不会显示")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--use")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    profiles = root / ".model-profiles"
    active = root / ".env"
    if args.use:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.use):
            parser.error("配置名只能包含小写字母、数字和连字符")
        selected = profiles / (args.use + ".env")
        if not selected.is_file():
            parser.error("找不到该本地配置")
        values = model_values(selected)
        if not all(values[name] for name in MODEL_FIELDS[:3]):
            parser.error("该配置缺少服务地址、模型名或密钥")
        active.write_text(
            replace_model_fields(active.read_text(encoding="utf-8-sig"), values),
            encoding="utf-8",
        )
        print("已切换到 " + args.use + "；重启后端后生效。")
    current = model_values(active)
    for path in sorted(profiles.glob("*.env")):
        if path.stem.startswith("original-"):
            continue
        values = model_values(path)
        print(
            json.dumps(
                {
                    "profile": path.stem,
                    "active": values == current,
                    "host": urlsplit(values["DEEPSEEK_BASE_URL"]).hostname,
                    "model": values["DEEPSEEK_MODEL"],
                    "key_configured": bool(values["DEEPSEEK_API_KEY"]),
                },
                ensure_ascii=False,
            )
        )


if __name__ == "__main__":
    main()
