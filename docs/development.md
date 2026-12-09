# 开发与发布

[返回 README](../README.md) · [架构说明](architecture.md) · [更新日志](../CHANGELOG.md)

## 本地开发

在仓库根目录运行以下命令。

```bash
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q
ruff check .
ruff format --check .
```

使用 Python 3.12 虚拟环境。AstrBot 安装插件时会处理 `requirements.txt`。

## 部署与接口参考

- [AstrBot Docker 部署](https://docs.astrbot.app/deploy/astrbot/docker.html)
- [Native Docker 部署](https://github.com/thisnick/agent-wechat/tree/v4.1.0/deploy/native)
- [Native v4.1.0 API](https://github.com/thisnick/agent-wechat/blob/v4.1.0/docs/src/content/docs/zh-cn/api/overview.mdx)
- [Native v4.2.0 适配开发规格](SPEC-native-v4.2.0-adaptation.md)

插件 v0.4.0 适配 AstrBot v4.30.0 的插件市场元数据和可视化视图声明。AstrBot v4.29.3 通过目录自动发现连接面板。

## 发布源码包

推送到 `main` 分支且 `metadata.yaml` 中的 `version` 变化时，自动打包、创建对应的 `v<版本号>` 标签，
并发布 GitHub Release。仅修改描述等其他元数据不会发布，普通代码推送也不会触发该工作流。
也可在 GitHub **Actions → Package and Release → Run workflow** 手动打包，
完成后从该次运行的 Artifacts 下载源码 ZIP 和 SHA-256 校验文件；在分支上手动运行不会发布 Release。
源码包包含当前提交的 Git 跟踪文件，顶层目录为 `astrbot_plugin_wechat_native/`。

推送与 `metadata.yaml` 版本一致的标签（例如 `v0.3.10`）时，工作流自动创建 GitHub Release
并上传同样的两个文件。已有 Release 的附件会保留，重新运行不会覆盖；标签与版本不一致会停止发布。
自动发布时若版本标签已指向其他提交，也会停止并提示递增版本号，避免复用旧版本。
