# 从一次订单签名追到密钥版本

假设支付服务把签名密钥从 `orders-sign / v1` 换到了 `v2`。仓库可能一点都没变，应用只在部署时换了配置。要核对切换结果，可以先找出切换之后仍然使用 v1 的请求，再沿着调用链查入口。

![演示环境中的网关、订单签名和记账服务](demo/governance.png)

## 先用示例走一遍

1. 新建一个演示组织，打开「运行与迁移 → 导入观测 → 下载示例」。示例包含网关、支付、记账三个模拟片段。选择下载的 JSON 并导入。示例会像其他观测一样留在本机，建议使用独立的测试数据目录。
2. 在「调用链」搜索 `RSA`。点支付节点上的密钥版本，再展开对应资产，查看服务和最近使用时间。点服务名可以反查**同一环境、同一版本**涉及的调用链。
3. 在「证书与密钥」更新登记，填入算法、责任人和轮换日。新版本单独登记。用「创建迁移任务」记录验收条件，例如支付端改用 v2，验签端兼容存量订单，并核对约定观察期内 v1 的实际调用。
4. 在「迁移任务」把任务从待处理推进到进行中、待验证。确认完成时要填验证报告或变更单编号。验收失败可以退回，已完成的任务可以重新打开。处理人、说明和时间保留在历史中。系统不读取外部报告，验收由人完成。
5. 在外部密钥系统完成退役后，回到台账记录退役及可选替代版本。若后续导入的观测时间晚于台账退役时间，旧版本会显示「退役后仍使用」。晚到的历史记录按事件时间计算。采样、时钟偏差和未接入的服务都会影响判断，不能只凭零命中停用密钥。

示例没有绑定真实仓库。截图使用了单独构造的本地演示项目和匹配的提交号。只导入示例时不会显示源码候选。

## 接入已有的 OpenTelemetry 数据

脚本读取单份 OTLP Trace JSON 导出文件。使用项目的 Python 3.11 以上环境，在仓库根目录运行。下面的命令将结果按每批最多 500 条、480 KB 写入新目录，已存在的目录不会被覆盖。

```sh
.venv/bin/python scripts/atlas_events.py --env staging --out-dir data/import-01 < data/otlp.json
```

检查生成的文件，逐个从「导入观测」选择。省略 `--out-dir` 时，脚本将完整数组写到标准输出。脚本不监听网络，也不会把结果上传到密图或第三方。

| 数据 | 取值规则 |
| --- | --- |
| 服务、环境 | Resource 的 `service.name`，环境取 `deployment.environment.name` 或 `deployment.environment`，缺失才使用 `--env` |
| 调用关系 | 使用 `traceId`、`spanId`、`parentSpanId` 和 `startTimeUnixNano`，缺失父片段时单独展示 |
| 路由与版本 | `http.request.method` 和 `http.route` 组成路由模板。优先使用 `cipheratlas.commit`，也接受值为完整小写 Git SHA 的 `service.version` |
| TLS | `tls.protocol.name`、`tls.protocol.version`、`tls.cipher`、`tls.curve` 或 `cipheratlas.tls_group`。没有采集的协商组留空 |
| 应用补充字段 | `cipheratlas.operation`、`cipheratlas.algorithm`、`cipheratlas.key_alias`、`cipheratlas.key_version`、`cipheratlas.cert_sha256` 需要由应用实际记录 |

转换仅提取指定字段，忽略请求头、请求体、完整 URL 等。白名单无法辨别每一段字符串的含义。导入前请检查路由是模板、服务名可留存、密钥别名不含真实密钥。原始 OTLP 文件可能包含敏感内容，单独保管。

直接生成事件时，每个片段至少要有 `env`、`service`、`trace`、`span` 和带时区的 `time`。Trace ID 为 32 位十六进制，Span ID 和可选的 `parent` 为 16 位，均不能全零。密钥别名 `key` 和版本 `version` 必须成对出现。相同组织、环境、Trace ID、Span ID 的重复记录只计一次。内容冲突、父子成环或超出 256 层时整批回滚。

## 从 Python 应用已有的 TLS 连接取证

在应用完成握手后调用函数。下例的 `connection` 由应用提供，类型为 `SSLSocket` 或 `SSLObject`。示例生成一条独立记录。

```python
import json
from scripts.atlas_events import tls_event

event = tls_event(connection, service="checkout", env="staging")
print(json.dumps([event], ensure_ascii=False))
```

函数读取实际协议、密码套件和可获得的对端证书 SHA-256 指纹。若要接入现有调用链，可传入同一 `trace`、新的 `span` 和父片段 `parent`。可选参数 `include_public_cert=True` 会把对端公开证书放进导入文件。密图解析后只在数据库里保留元数据。也可以以后从「更新登记」补充指纹一致的单张 PEM 公钥证书。

证书指纹和公钥指纹分开保存。换证后可用公钥指纹核对公钥是否变化。到期日和轮换日按 UTC 计算，提前 30 天在页面上提示。这里只解析证书字段，不验证信任链、吊销状态或实际持钥权限。

## 从运行片段返回仓库

在「服务关联」把当前环境的服务绑定到组织内项目。只有完整提交号与该项目某次成功扫描一致，并且 HTTP 方法和路由模板匹配时，页面才列出该版本的源码候选。同一提交有多次成功扫描时取最后一次。候选涵盖这条路由静态可达的调用，某一行是否真的执行仍需运行证据。

没有运行数据也能工作。在「迁移任务」查看当前项目所选版本或组织最近成功版本的策略命中，从源码复核面板直接建任务。任务列表按组织汇总。管理员可导入、登记、关联和变更任务，复核员可以查看这些信息。组织用于分类，同一实例的账号可以查看不同组织。

运行观测、台账和任务保存在本机 SQLite。转移项目会移动源码任务并解除服务关联。删除项目会同时删除对应源码迁移任务及其历史。运行片段、证书、密钥记录及其任务留在原组织。密图不会自行轮换密钥、吊销证书或变更部署。

数据结构参考 [OpenTelemetry Trace 模型](https://opentelemetry.io/docs/specs/otel/trace/data-model/)、[Python ssl](https://docs.python.org/3/library/ssl.html) 和 [cryptography X.509](https://cryptography.io/en/latest/x509/reference/)。

## 关联发布制品

0.7 增加可选字段 `artifact` 和 `manifest`，分别标识现场执行文件和平台 manifest 的 SHA-256。[查看关联条件](artifacts.md)。
