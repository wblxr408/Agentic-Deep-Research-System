# 在自己的服务器运行 ADRS

在一台 Linux 主机上运行网页端、API、研究进程、PostgreSQL 和 Redis。浏览器只连接网页端。服务器负责搜索、读取、建索引和核验，模型调用仍使用你配置的提供商。

默认入口为服务器的 `127.0.0.1:18080`。前端 Nginx 将同源的 `/api` 请求转发给 API。API、数据库和 Redis 都没有发布到宿主机的端口。请使用支持 [`!override` 和 `!reset` 合并规则](https://docs.docker.com/reference/compose-file/merge/)的 Docker Compose，以及 Docker Engine 28 或更新版本。Docker 在[端口发布说明](https://docs.docker.com/engine/network/port-publishing/)中记录了旧版本回环端口可被同一二层网络访问的问题。

## 首次部署

在服务器的仓库根目录操作。先在仓库外生成独立的数据库密码和长期加密密钥。下面的命令只创建新文件，已存在时会退出。

```bash
python3 - <<'PY'
import os
from pathlib import Path
import secrets

directory = Path.home() / ".config" / "adrs"
directory.mkdir(mode=0o700, parents=True, exist_ok=True)
fd = os.open(directory / "server.env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as output:
    output.write("ADRS_DB_PASSWORD=" + secrets.token_hex(32) + "\n")
    output.write("SECURITY_ENCRYPTION_KEY=" + secrets.token_hex(32) + "\n")
PY
```

在该文件中补充自己的 `LLM_PROVIDER`、`LLM_MODEL`、`LLM_API_BASE` 和 `LLM_API_KEY`。模型地址须能从服务器容器访问。没有备用模型时省略 `LLM_FALLBACK_PROVIDER` 这一行，空字符串会被模型配置校验拒绝。

环境文件中的值由 Compose 在运行时传给服务。不要把密钥写入 Dockerfile、前端变量或构建参数，也不要分享包含密钥的完整 `docker compose config` 输出。两份 [Docker 构建上下文排除规则](https://docs.docker.com/build/concepts/context/#dockerignore-files)会排除本地环境文件和工具配置。能管控 Docker 的人员仍能读取运行时变量。

在同一终端定义以下函数，始终把自部署配置放在基础文件之后。单独执行基础配置会额外发布多个端口。项目名决定卷名，后续更新保持不变。

```bash
adrs_private_compose() {
  docker compose -p adrs-private --env-file "$HOME/.config/adrs/server.env" \
    -f docker-compose.yml -f compose.selfhost.yml "$@"
}
adrs_private_compose config --quiet
adrs_private_compose up --build -d
```

首次构建会下载 PyTorch CPU 版、浏览器、文档排版组件和图表处理依赖。API 初始化数据库后，独立研究进程接收任务。API 与研究进程共用 `webcache` 卷中的 SQLite 网页缓存和索引。该方案适用于单机本地卷。

## 可选的自有搜索服务

如果已有对外提供 JSON 搜索的 SearXNG，可在 `server.env` 中添加 `SEARXNG_URL=https://lookup.example.org`，改用实际服务的 HTTPS 根地址。ADRS 会将本次公开检索词发往该服务的 `/search` 路径。留空时只用已启用的其他来源。该设置只传给 API 和研究进程，前端无需配置。

搜索服务需能通过 ADRS 的公网访问校验。不要把令牌写进网址，也不要把数据库地址、内网地址或 Docker 服务名作为搜索服务地址。返回的网址仍要经过独立的下载、正文筛选和原文核验。

## 从自己的电脑使用

在自己的电脑上保持以下 SSH 隧道，把 `user@server` 换成自己的登录信息。

```bash
ssh -N -L 127.0.0.1:18080:127.0.0.1:18080 user@server
```

打开 [http://localhost:18080](http://localhost:18080)，先创建管理员账号。服务启用生产鉴权和安全 Cookie，关闭公开注册。浏览器对 [localhost 的安全 Cookie 有例外](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie#secure)，请保留这个主机名。首次初始化期间，只有可信用户应当能访问服务器回环端口。

选择“全网深潜”，填写目标阅读页数 240，然后查看研究预览。没有更低的限制时，预览应给出 2,400 个候选网址、240 页阅读目标、最多 6 轮和单站 16 页上限。arXiv 另限 10 页。也可直接提问“搜索上千个网页，实际阅读 240 个网页，调研……”。明确写入问题的更低上限优先。选择规模不会自动加上总 token 限额，模型调用仍可能产生费用。

提交后核对实际发现的网址、成功取得原文的页面、独立来源和报告中有原文支持的结论。搜索摘要不能代替原文。目标数量也不代表实际成功数量。任务保存在服务器，重新登录后可以查看历史记录。更新前备份 PostgreSQL 和持久卷，并单独保存最初的 `server.env`。丢失长期密钥会影响已加密配置的恢复。

## 可选的外层 HTTPS 反向代理

在同一服务器上终止 TLS 并代理到 `http://127.0.0.1:18080`。保留原始 Host 和 Origin，关闭对事件流的缓冲，给长任务留出读取时间。把实际域名和唯一允许的浏览器来源加入 `server.env`，然后用相同的函数执行 `adrs_private_compose up -d`。

```dotenv
ADRS_PUBLIC_HOST=research.example.org
ADRS_PUBLIC_ORIGIN=https://research.example.org
```

公开入口由部署者在边缘代理控制。保留应用登录和项目许可限制。用户自有部署在每次上线时重新核对 [Anthropic 的出站地址](https://platform.claude.com/docs/en/api/ip-addresses)及 [Claude 浏览器与爬虫清单](https://claude.com/.well-known/sail)，按真实来源 IP 独立拒绝其中现行的出站地址与网段，同时拒绝可识别的 Anthropic 爬虫标识。只从受信任的上游代理取得真实地址。不要扩大到整个云厂商或影响正常出站 API 调用。上线时分别验证拒绝规则和正常用户登录、提交研究及读取报告。默认回环配置不包含外层代理或对公网的访问规则。
