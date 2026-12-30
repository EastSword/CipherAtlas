# <img src="console/icon.svg" width="36" alt=""/> 密图 · CipherAtlas

密图在本机扫描 GitHub 和 GitLab 仓库，把密码库调用按项目和 Git 提交整理成清单。选两个版本，就能看到哪些算法的调用变了，点开文件名可以回到对应提交的源码行。

## 组织总览

把仓库归入组织后，按算法、库、文件或项目查找调用。总览对每个仓库只取最近一次成功的扫描。下图里的 6 个项目中有 5 个命中了规则，合计 1,146 条记录，427 条还不能确定算法。点击项目名即可查看对应版本，点击源码位置可以核对当时的实现。

![组织内的算法分布和源码位置](field/organization.png)

## 版本对比

下图对比了 Werkzeug 3.1.9 和主分支的提交 `8c997aa1b7`。扫描记录从 54 条变成 55 条。展开差异，才看得出 SHA-1 少了 10 条，SHA3-256 多了 10 条。在 `http.py` 里，这次改动影响了 HTTP 缓存标签 ETag 的生成方式。

![密图的版本对比页，按 http.py 筛选 Werkzeug 的算法变化](field/versions.png)

## 在 Cryptogrep 基础上做了哪些改进

- **登录和审计**。管理员可创建复核员、管理组织、移除或删除项目。审计日志记录登录、连接、复核、导出、规则修改和项目管理操作。
- **查看和配置规则**。按语言浏览库、模块和方法，查看参数如何决定算法。管理员可以排除语言、库或精确方法，也可以给精确方法指定算法。调整只对新任务生效。
- **批量导入和定时扫描**。用 GitHub 或 GitLab 只读令牌选择仓库，也可以直接粘贴公开仓库地址。按分支设置扫描周期，每次保留实际提交号。支持自建 GitLab。
- **扩展识别范围**。增加 Python `gmssl` 的部分 SM2、SM3、SM4 接口，以及 Rust `sha2`、`sm3` 的部分调用和导入别名。Rust 分析不展开宏，也不判断 Cargo feature 是否启用。
- **按版本对比**。按文件、库、接口、算法和操作比较原始记录的数量。只挪行号不会产生增减。同一文件内一处删除、一处新增的同类调用可能相互抵消。
- **人工复核**。查看源码上下文，修正算法或标记误报，填写判断依据。原始结果与修订记录分开保存。清单和差异都能导出为 JSON。

密图统计的是源码中的调用记录。要确认生产环境实际用了哪种算法、哪一版密钥，还需要部署配置或运行记录。

## 在本机运行

需要 macOS 或 Linux、Git、[uv](https://docs.astral.sh/uv/) 和 Python 3.11 或更高版本。首次安装依赖和下载语法包需要联网。

```sh
git clone https://github.com/EastSword/CipherAtlas.git
cd CipherAtlas
./run.sh
```

打开 [本机页面](http://127.0.0.1:8765/)。首次启动或从 0.2 升级后，请在页面中选择本机的 `data/setup-code.txt`，创建管理员并设置长密码。没有默认密码。初始化完成后文件自动删除，已有项目归入「未分组」。

登录后，点击「批量导入」，选择「公开仓库」，粘贴下面两行。试用无需令牌。

```text
https://github.com/pallets/werkzeug 3.1.9
https://github.com/pallets/werkzeug main
```

在「扫描计划」查看进度。两次扫描完成后，进入 Werkzeug 的「版本对比」，选择对应批次，搜索 `http.py`。主分支会更新，实际结果可能和截图不同。

关闭浏览器后定时扫描仍会运行。按 Ctrl+C 停止服务，调度随之暂停。更换端口可执行 `CG_PORT=8877 ./run.sh`。令牌权限、定时任务和导出选项见[使用说明](console/使用说明.md)。

## 使用边界

服务只监听 `127.0.0.1`。组织用于分类，复核员可查看全部组织。未提供租户隔离、HTTPS 或系统级沙箱，请勿向公网开放端口。只扫描有权访问且可信的仓库。

持久令牌保存在系统钥匙串，临时令牌仅用于单次批量任务。每次扫描都会保留一份浅克隆，默认与 SQLite 数据库一同存放在 `data/`，请留意磁盘占用。导出文件可能包含内部仓库路径和复核备注，分享前请检查。

## 开发与许可

```sh
uv sync --frozen
uv run --frozen pytest -q
uv run --frozen ruff check console
./cg scan --no-cache -l python console
```

密图采用 [MIT 许可](LICENSE)。扫描引擎随项目一同提供，基于 Trail of Bits 的 [Cryptogrep 1.3.0](https://github.com/trailofbits/cryptogrep/tree/bfda43e8a6ec86608f06222ad8d318c7e149a0f5) 修改，保留[上游版权声明和 MIT 许可](cryptogrep/LICENSE)。
