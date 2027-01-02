# 0.7 · 把制品证据挂到一次源码扫描

管理员打开一个已完成的项目版本，选择「制品证据」。已有 CycloneDX 1.7 JSON 时可直接导入，不需要在工作台安装 CBOMx。只导入报告时保留“待归属”。需要版本对比、跳回源码和观测关联时，一起选择下面的构建声明。

## 从单个程序开始

以下命令在对应项目的干净构建目录中运行。ATLAS 指向密图根目录。示例假设 ./app 已由当前提交构建，实际应由 CI 传入准确的源码版本。旧文件、脏工作区和错误的编译参数都会影响声明的可信度。

```sh
export ATLAS=/path/to/CipherAtlas
cbomx scan ./app --spec 1.7 --policy none --strict -o app.cdx.json
python3 "$ATLAS/scripts/atlas_build.py" \
  --report app.cdx.json --artifact ./app --commit "$(git rev-parse HEAD)" \
  --label build-01 --platform linux/arm64 --profile release \
  --scope file --settings cbomx-default-none --strip no > build.json
```

构建助手使用 Python 3.11+ 标准库。它只读取本地文件，计算报告和目标文件的 SHA-256，检查报告是否含该文件摘要。它不执行待分析程序，不发送文件。`--settings` 请填稳定的扫描参数与规则集标识，不填凭据。报告必须使用原始 UTF-8 字节，导出后重新排版会改变摘要。

在页面分别选择 app.cdx.json 和 build.json，校验后保存。输入提交必须与选中版本完全一致。按源扫描、报告原文字节和归一化声明去重。重复上传不会创建第二份完全相同的记录。要补充声明，可再次导入同一份原报告并附上声明，核对后再撤销待归属的记录。

## Rust 构建

```sh
cargo build --locked --release --message-format=json > cargo.jsonl
APP=target/release/my-app
cbomx scan "$APP" --spec 1.7 --policy none --strict -o app.cdx.json
python3 "$ATLAS/scripts/atlas_build.py" \
  --report app.cdx.json --artifact "$APP" --commit "$(git rev-parse HEAD)" \
  --label rust-01 --platform linux/arm64 --profile release \
  --settings cbomx-default-none --cargo-log cargo.jsonl --lock Cargo.lock > build.json
```

每次构建单独保存日志，在下一轮覆盖文件前生成声明。脚本只选与可执行文件路径唯一匹配的 compiler-artifact，要求 build-finished 成功。features 是本目标所属包在该记录中列出的功能，不是依赖的所有开关。没有日志的未知值与明确的空数组分开显示。锁文件只保存摘要。脚本无法证明日志与文件来自同一次受信任构建。

## 镜像和运行事件

- 按有效文件系统扫描的容器报告使用 `--scope image --manifest platform-manifest.json`。manifest 必须是对应架构原始 manifest 的字节，不能用归档、标签、配置或多架构索引代替。`--artifact` 指向镜像中提取的实际程序副本。`--scope history` 用于全层报告，`--scope archive` 用于其他归档，二者仅供查看。
- 程序核对报告、提交和文件摘要等字段，检查 manifest 的基本结构并计算摘要。它不会重新解开镜像验证层归属，也不会验证构建者签名。由交付方保存 CI 证明和镜像文件对应关系。平台、视图、配置依赖声明方据实提供。
- 在「运行与迁移」给服务绑定仓库。沿用[已有运行事件](runtime.md)，在实际观测发生时附带 `commit`、`artifact`、`operation`、`algorithm`。镜像实例另附 `manifest`。两个摘要接受 64 位小写十六进制，允许 sha256: 前缀。用 OTLP 转换时指定 `cipheratlas.artifact_sha256` 与 `cipheratlas.manifest_sha256`。不要把声明值当成现场观测回填。
- 只关联当前组织、当前项目已绑定服务的匹配事件。只给出提交或健康检查不能证明算法执行。显示最近 100 条匹配记录和计数。事件来源、内容均未做密码学证明，不自动确认某个具体源码行或某个动态库执行过。复核员的可见范围仍为本机所有组织。

## 核对与撤销

在当前构建下选择同项目的基准报告。按组件类型和名称比较数量，另列同名组件的证据类型数量变化。两个构建可以来自同一提交。范围、平台、扫描设置、引擎版本必须明确且一致。覆盖未完成或提交和文件归属不足时，仍能看单份结果与参数差异，暂停组件增减判断。即使都为空也不能证明功能相同。

在组件筛选中选择算法，可回查同名源码位置。精确名称相同只代表候选。展开定义、导入、常量、OID、协议或证书记录，查看原文和匹配置信度。位置无法唯一对应到文件时不推测归属。未再识别不自动修改复核或迁移任务。可展开“源码有记录，制品未报同名组件”，排查条件编译或名称差异。

## 数据边界

- 单份报告上限 5 MiB，声明上传上限 64 KiB，HTTP JSON 请求上限 8 MiB。离线校验固定版 CycloneDX 1.7 schema。顶层组件最多一万项，不接收嵌套组件。视图读取顶层 components，metadata、服务、依赖边和其他扩展不做完整图谱转换。CBOMx 专有位置和覆盖属性有专门解析，未识别的证据按未知显示。
- 仅导入可信、脱敏的报告。原文压缩存入本机 catalog.sqlite，压缩不提供保密性。敏感字段提示不能替代脱敏。管理员可导入、导出原报告和撤销，操作进入审计。撤销只删除选定报告。删除项目清理随附报告，转移项目跟随项目重新判断服务绑定。
- 应用保留 MIT 许可。本版未内置 CBOMx 引擎。离线校验使用 [CycloneDX 的独立 Apache-2.0 schema 与声明](../console/schema/README.md)。
