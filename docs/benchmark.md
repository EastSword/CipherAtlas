# CipherAtlas 0.4 对标与引擎验证

更新于 2026-12-30。下表依据产品公开说明和开源项目文档。我们在本机做了 Cryptogrep 基线对照，未对第三方商业产品做准确率排名或性能实测。

## 做一次迁移评估，工程师需要什么

假设准备调整一套订单签名服务。清单里写着 RSA，却可能同时包含公钥声明、签名调用、验签调用和测试样例。负责改签名服务的人需要知道具体入口，负责验签的人要知道哪些调用方得一起改。两个人还得确认库的默认行为有没有被配置改写。

密图先把能从源码中确认的部分拆开。选「仅看业务源码」，从「算法血缘」选密码 API，定位签名和验签函数。若引擎提供了参数来源，展开后可以看到具体行列。例如示例中的签名调用用第 3 个参数指定了摘要算法。若只在同一个函数看见 SHA-256 和 RSA，页面只表示共现。线上实际使用哪个密钥、客户端是否仍使用旧版本，仍然要查部署和运行记录。

| 参考对象 | 有用的能力 | 密图已经能做什么 | 下一步该补的证据 |
| --- | --- | --- | --- |
| [IBM Quantum Safe Explorer](https://www.ibm.com/new/product-blog/empowering-cios-to-accelerate-crypto-agility-with-ibm-quantum-safe-explorer) | 汇总多个应用的算法、库和密钥长度 | 按组织下钻到项目和提交，展示引擎能确定的密钥长度 | 服务负责人、部署环境、业务变更窗口 |
| [三未信安密码服务平台](https://www.sansec.com.cn/product/62.html) | 关联应用、设备、密钥管理和用量 | 能追溯源码位置，无法据此确认线上设备和密钥 | 用脱敏的服务标识、密钥版本与调用事件关联部署 |
| [CBOMkit](https://github.com/cbomkit/cbomkit) | 分析资产关系、保存清单、按策略核查 | 每次成功扫描保留 CBOM 和三组策略结果 | 导入外部 CBOM，跨团队归并资产和责任人 |
| [Sonar Cryptography](https://github.com/cbomkit/sonar-cryptography) | 识别源码中的密码用途，提供实验性行为标注 | 区分调用、类型引用和其他引用，保留已解析的参数来源 | 为更多框架建立业务行为与入口的验证样例 |
| [CBOMkit Theia](https://github.com/cbomkit/cbomkit-theia) | 从目录和容器镜像补充证书、密钥、配置等资产 | 当前只分析源码 | 对照构建产物和部署清单，区分仓库内依赖与实际交付依赖 |
| [cdxgen 的 Go 证据模型](https://github.com/cdxgen/cdxgen/blob/master/docs/GO_EVINSE_GOLEM.md) | 记录包、协议、操作与算法的关系 | 在 Go 源码中追溯导入路径、函数和部分路由 | 接入构建标签、接口派发及二进制实际依赖 |

优先级最高的是让一条新发现有明确归属。下一步可以按部署版本接入服务目录，匹配不到就列出待分配项。其次再用构建清单校验依赖是否进入产物。运行侧只需要事件和版本标识，无需采集密钥原文或业务报文。

## 和上游有哪些差别

对照基线为 [Cryptogrep 1.3.0 源码快照 bfda43e](https://github.com/trailofbits/cryptogrep/tree/bfda43e8a6ec86608f06222ad8d318c7e149a0f5)。内置源码增加 Rust 插件、Rust 和 Python gmssl 目录，并在扫描器捕获解码错误后记录跳过文件。上游使用七个插件覆盖多个语言和语法，密图增加 Rust 后共有八个插件。Java 与 Kotlin 共用部分目录，插件数不能当成独立语言数。

| 项目 | 内置命令行 ./cg | Web 控制台 |
| --- | --- | --- |
| 源码匹配与分类 | 保留上游扫描入口 | 使用同一个扫描器。按文件扩展名、大小、语言开关和本地规则过滤 |
| 策略 | 可加载策略文件并配置退出状态 | 执行随项目提供的 legacy、quantum-vulnerable、ecc-128，分开显示命中和待定 |
| 导出 | 原生 JSON、CycloneDX、SARIF | 项目版本支持三种格式。组织清单与人工复核使用密图 JSON |
| 自定义目录和构建 | 支持上游 catalog、build 等参数 | 页面可排除语言、库和精确方法，或修订方法映射，不能构建自定义目录 |
| 排除、缓存、CI 退出码 | 支持命令行参数 | 本地扫描调度独立管理，不逐项映射命令行选项 |

### 复现对照

在密图根目录运行。脚本会导入指定目录的 Python 代码，只使用已核对的上游源码。

```sh
git clone https://github.com/trailofbits/cryptogrep.git ../cryptogrep-baseline
git -C ../cryptogrep-baseline checkout --detach bfda43e8a6ec86608f06222ad8d318c7e149a0f5
uv run --frozen python scripts/verify_engine.py ../cryptogrep-baseline
uv run --frozen pytest -q
```

两个独立进程读取同一套上游 fixtures，逐条比较 Finding.to_dict 的结果，包括位置、库、符号、分类及参数证据。比较结果如下。

| 插件 | 上游命中 | 内置引擎命中 | JSON 差异 |
| --- | ---: | ---: | ---: |
| cpp | 745 | 745 | 0 |
| go | 257 | 257 | 0 |
| java | 275 | 275 | 0 |
| javascript | 76 | 76 | 0 |
| kotlin | 192 | 192 | 0 |
| python | 129 | 129 | 0 |
| swift | 228 | 228 | 0 |
| 合计 | 1,902 | 1,902 | 0 |

内置引擎测试 4,826 项通过，8 项跳过。首次在原版用例目录运行时，环境禁用彩色终端导致 8 条帮助文本断言失败，恢复颜色后原用例全部通过。原版样例目录没有 Rust 样例，新增插件的样例存在性检查在内置测试目录通过。上述一致性只涉及这批样例，不给出全语言召回率或生产环境的准确率承诺。
