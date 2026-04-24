# xzclaw 网页归档抓取器

这个项目用于将你有权访问的网页内容通过 Chromium 真浏览器渲染后保存为 `MHTML` 文件。

当前示例配置已经默认指向：

- `article_ids: [91971]`
- 自动拼接后的实际抓取地址：`https://xz.aliyun.com/news/91971`

并且会把真正归档的文章链接限制为：

- `https://xz.aliyun.com/news/<文章编号>`
- 例如 `https://xz.aliyun.com/news/91971`

如果你需要批量指定文章，只需要修改编号列表，不需要手写完整 URL。

## 功能说明

- 支持直接填写文章编号，自动拼接为文章详情页 URL。
- 支持在 JSON 配置中直接填写种子 URL。
- 支持通过文本文件批量导入 URL，每行一个。
- 支持通过文本文件批量导入文章编号，每行一个。
- 支持同域链接自动发现，并按深度继续抓取。
- 支持等待 JavaScript 渲染、自动滚动页面，再导出完整 MHTML 快照。
- 支持失败重试、并发控制、按域名限速、日志记录。
- 默认遵守 `robots.txt`。

## 不包含的能力

- 不提供代理池轮换。
- 不提供随机 User-Agent 轮换。
- 不提供动态 Cookie 生成。
- 不提供绕过站点防护或风控的伪装逻辑。

如果你需要抓取自己有权限访问的登录后页面，可以先用 Playwright 生成自己的会话状态文件，再在配置里设置 `storage_state_path`。

## 安装依赖

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

## 运行方式

```bash
python crawler.py --config config.example.json
```

## 配置说明

- `article_ids`：文章编号列表，例如 `[91971, 91972]`。脚本会自动拼接为 `https://xz.aliyun.com/news/<文章编号>`。
- `article_ids_file`：可选的文章编号文件路径，每行一个编号。
- `article_url_template`：文章详情页模板，默认是 `https://xz.aliyun.com/news/{id}`。
- `seed_urls`：直接抓取的文章详情页 URL 列表，建议使用 `https://xz.aliyun.com/news/<文章编号>` 这种格式。
- `discovery_entry_urls`：用于自动发现文章链接的入口页，例如 `https://xz.aliyun.com/news/`。
- `url_file`：可选的 URL 文本文件路径，每行一个地址。
- `allowed_domains`：允许抓取和跟进的域名范围。
- `allowed_url_prefixes`：允许抓取的 URL 前缀范围。当前示例限制为 `https://xz.aliyun.com/news/`。
- `allowed_url_patterns`：允许真正进入抓取队列的 URL 正则规则。当前示例限制为 `^https://xz\\.aliyun\\.com/news/\\d+$`。
- `max_depth`：从种子页开始自动发现链接时的最大深度。
- `max_pages`：抓取任务总数上限。
- `concurrency`：并发 worker 数量。
- `per_domain_delay_seconds`：同一域名两次访问之间的最小间隔。
- `navigation_timeout_ms`：页面导航超时。
- `network_idle_timeout_ms`：等待页面网络稳定的超时。
- `post_navigation_wait_ms`：导航完成后额外等待的毫秒数，用于处理站点跳转、挑战页刷新或延迟渲染。
- `retries`：单个页面失败后的最大重试次数。
- `retry_backoff_seconds`：每次重试前的退避时间基数。
- `discover_links`：是否自动提取并继续抓取链接。
- `respect_robots_txt`：是否遵守 `robots.txt`。
- `headless`：是否使用无头浏览器模式。
- `auto_scroll`：是否自动滚动页面以触发懒加载内容。
- `wait_until`：导航等待策略，可选 `commit`、`domcontentloaded`、`load`、`networkidle`。
- `user_agent`：可选，手动指定一个固定的 User-Agent。
- `storage_state_path`：可选，加载或保存 Playwright 会话状态文件。

## 输出结果

- 归档文件默认保存在 `archives/` 目录。
- 日志默认保存在 `logs/crawler.log`。
- 文件名会基于网页标题或 URL 路径生成，并附带哈希后缀，避免重名冲突。

## 当前站点规则

- 编号填写方式：`91971`
- 自动发现入口：`https://xz.aliyun.com/news/`
- 文章详情页规则：`https://xz.aliyun.com/news/<文章编号>`
- 示例：`https://xz.aliyun.com/news/91971`

## 使用示例

如果你只想抓取指定编号的文章，可以这样配：

```json
{
  "article_ids": [91971, 91972],
  "article_url_template": "https://xz.aliyun.com/news/{id}"
}
```

如果你想从文件读取编号，可以新建一个文本文件，例如：

```text
91971
91972
91973
```

然后在配置里设置：

```json
{
  "article_ids_file": "article_ids.txt",
  "article_url_template": "https://xz.aliyun.com/news/{id}"
}
```
