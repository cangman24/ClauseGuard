# 本地模型配置

密钥保存在 `.env` 和 `.model-profiles/`，两个位置由 Git 忽略。此文档不包含密钥。

| 配置名 | 服务 | 用途 |
| --- | --- | --- |
| `deepseek-official` | DeepSeek 官方 API | 当前启用 |
| `campus-20261204` | 原学校服务 `llmv1.ahau.edu.cn` | 保留备用；2026-12-04 验证返回 503 |

项目目录执行：

```powershell
.venv/Scripts/python.exe -m scripts.model_profile --list
.venv/Scripts/python.exe -m scripts.model_profile --use campus-20261204
.venv/Scripts/python.exe -m scripts.model_profile --use deepseek-official
```

切换只更新四项模型配置，其他数据库和应用配置保留；重启后端后生效。
切换前的完整原文件为 `.model-profiles/original-before-official-20261204.env`。
模型可用性以真实请求为准，配置存在并不表示服务连通。
