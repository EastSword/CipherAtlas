"use strict";
const artifactView = (() => {
  const panel = $("#artPanel"),
    trigger = $("#artTab");
  let seq = 0,
    selectedId = 0,
    base = 0;
  const kinds = {
    "external-dependency": "外部导入",
    "defined-symbol": "符号定义",
    "implementation-signature": "常量特征",
    "encoded-identifier": "DER 标识",
    "ascii-identifier": "文本标识",
    "data-symbol": "数据符号",
    "protocol-marker": "协议标记",
    "certificate-parameters": "证书参数",
    "embedded-key-material": "材料标记",
    unknown: "类型未知",
  };
  const scope = {
    file: "单文件",
    image: "有效镜像",
    history: "历史全层",
    archive: "归档",
  };
  const cover = {
    complete: "范围内扫描完成",
    partial: "部分覆盖",
    unsupported: "格式不支持",
    unknown: "覆盖未知",
  };
  const fields = {
    commit: "提交",
    platform: "目标平台",
    settings: "扫描配置",
    profile: "构建模式",
    strip: "去符号",
    features: "Cargo features",
    artifact: "目标文件",
    manifest: "平台 manifest",
    lock: "锁文件",
    report: "报告摘要",
  };
  function add(parent, tag, text, cls) {
    const item = el(tag, text, cls);
    parent.append(item);
    return item;
  }
  function act(parent, text, fn, cls = "plain") {
    const b = add(parent, "button", text, cls);
    b.type = "button";
    b.onclick = () => busy(b, fn);
    return b;
  }
  function line(parent, text, cls = "hint") {
    return add(parent, "p", text, cls);
  }
  function select(parent, label, values, value) {
    const node = add(parent, "label", label),
      control = add(node, "select");
    options(control, values);
    control.value = value;
    return control;
  }
  const desc = (r) =>
    "#" +
    r.id +
    "  ·  " +
    (r.meta.label || r.meta.report.slice(0, 10)) +
    "  /  " +
    (r.meta.commit?.slice(0, 9) || "待归属");
  function close() {
    seq++;
    panel.hidden = true;
    trigger.classList.remove("chosen");
    panel.replaceChildren();
  }
  function sync(run, keep) {
    trigger.disabled = run?.state !== "完成";
    if (
      !panel.hidden &&
      (!keep || current?.id !== run?.id || current?.org !== run?.org)
    ) {
      close();
      $("#inventory").hidden = false;
      $("#overview").classList.add("chosen");
      selectedId = base = 0;
    }
  }
  async function open() {
    const epoch = ++seq,
      run = current.id,
      org = current.org;
    const call = (action, args = {}) =>
      api("artifact-" + action, { run, org, ...args });
    diffRequest++;
    $("#inventory").hidden = $("#diff").hidden = true;
    for (const s of ["#changes", "#overview"]) $(s).classList.remove("chosen");
    trigger.classList.add("chosen");
    panel.hidden = false;
    panel.replaceChildren();
    line(panel, "正在读取制品报告…");
    try {
      const list = await call("list");
      if (epoch !== seq) return;
      panel.replaceChildren();
      const here = list.filter((r) => r.run === run);
      if (!here.some((r) => r.id === selectedId)) selectedId = here[0]?.id || 0;
      if (!list.some((r) => r.id === base && r.id !== selectedId)) base = 0;
      const bar = add(panel, "div", null, "atRow");
      if (selectedId) {
        const choose = select(
          bar,
          "当前构建",
          here.map((r) => [desc(r), r.id]),
          selectedId,
        );
        choose.onchange = () => {
          selectedId = Number(choose.value);
          open();
        };
        const compare = select(
          bar,
          "比较基准",
          [
            ["选择同项目的另一份报告", 0],
            ...list
              .filter((r) => r.id !== selectedId)
              .map((r) => [desc(r), r.id]),
          ],
          base,
        );
        compare.onchange = () => {
          base = Number(compare.value);
          open();
        };
        act(bar, "刷新", open);
      } else add(bar, "h2", "从一次构建开始");
      const form = add(panel, "form", null, "atCard atForm");
      form.hidden = !!selectedId;
      if (session.role === "admin") {
        if (selectedId)
          act(
            bar,
            "＋ 导入 CBOM",
            () => {
              form.hidden = !form.hidden;
            },
            "",
          );
        importer(form, call, epoch);
      } else form.remove();
      if (!selectedId) {
        line(
          panel,
          "当前源码版本尚无报告。管理员可导入 CycloneDX 1.7 JSON。构建声明可以稍后随原报告重新导入。",
        );
        for (const r of list.slice(0, 12))
          act(
            panel,
            "转到 " + desc(r),
            async () => {
              await load(r.run);
              if (current.id === r.run) {
                selectedId = r.id;
                await open();
              }
            },
            "quiet",
          );
        return;
      }
      const id = selectedId;
      const body = add(panel, "div", null, "atStack");
      const d = await call("detail", { id, baseline: base });
      if (epoch !== seq) return;
      summary(body, d, list.find((r) => r.id === base)?.meta);
      explore(body, d);
      if (session.role === "admin") {
        const footer = add(body, "div", null, "atRow");
        act(footer, "导出原始 CBOM", async () => {
          const data = await call("export", { id });
          const a = el("a");
          a.href = URL.createObjectURL(
            new Blob([data.raw], { type: "application/json" }),
          );
          a.download = "CipherAtlas-build-" + id + ".json";
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 3000);
        });
        act(
          footer,
          "撤销本次导入",
          async () => {
            if (
              !confirm("删除本地制品报告 #" + id + "？保留源码复核和运行观测。")
            )
              return;
            await call("drop", { id });
            if (epoch === seq) await open();
          },
          "quiet",
        );
      }
    } catch (e) {
      if (epoch === seq) line(panel, e.message, "atWarn");
    }
  }
  function importer(form, call, epoch) {
    add(form, "h3", "导入制品清单");
    line(
      form,
      "报告和声明保存在本机 SQLite。仅选择已脱敏的文件，不要上传程序、密钥或凭据。",
    );
    const inputs = add(form, "div", null, "atRow");
    function file(label, required) {
      const wrap = add(inputs, "label", label),
        input = add(wrap, "input");
      input.type = "file";
      input.accept = ".json,.cbom";
      input.required = required;
      return input;
    }
    const report = file("CycloneDX 1.7 · 最大 5 MiB", true),
      build = file("构建声明 · 可选", false);
    const go = add(inputs, "button", "校验并导入");
    const help = add(form, "details");
    add(help, "summary", "如何归属到这次构建？");
    line(
      help,
      "在构建目录使用 scripts/atlas_build.py 生成声明。只导入报告时可查看证据，不推断提交和运行归属。",
    );
    add(
      help,
      "code",
      "python3 scripts/atlas_build.py --report cbom.json --artifact ./app --commit " +
        current.sha +
        " --platform linux/arm64 --settings default --label build-01 > build.json",
    );
    const status = line(form, "");
    status.setAttribute("role", "status");
    form.onsubmit = async (e) => {
      e.preventDefault();
      go.disabled = true;
      try {
        if (
          report.files[0].size > 5 * 1024 * 1024 ||
          build.files[0]?.size > 65536
        )
          throw Error("报告上限 5 MiB，声明上限 64 KiB");
        const raw = new TextDecoder("utf-8", {
          fatal: true,
          ignoreBOM: true,
        }).decode(await report.files[0].arrayBuffer());
        const meta = build.files[0]
          ? JSON.parse(await build.files[0].text())
          : {};
        status.textContent = "正在核对报告与文件摘要…";
        if (epoch !== seq) return;
        const result = await call("import", { raw, build: meta });
        if (epoch !== seq) return;
        selectedId = result.id;
        base = 0;
        await open();
        if (!panel.hidden)
          panel.prepend(
            el(
              "p",
              result.duplicate
                ? "已定位到相同报告，未重复保存。"
                : "已保存到本机。",
              "atOK",
            ),
          );
      } catch (err) {
        status.className = "atWarn";
        status.textContent =
          err instanceof SyntaxError ? "构建声明 JSON 格式错误" : err.message;
      } finally {
        go.disabled = false;
      }
    };
  }
  const val = (m, k) =>
    Array.isArray(m[k]) ? m[k].join(", ") || "未启用" : m[k] || "未知";
  function summary(root, d, b) {
    const m = d.meta,
      r = d.runtime.counts,
      header = add(root, "div", null, "atCard");
    add(
      header,
      "strong",
      (m.engine || "引擎未知") +
        "　 /　" +
        (scope[m.scope] || "范围未声明") +
        "　 /　" +
        cover[m.coverage],
    );
    const flow = add(header, "div", null, "atFlow");
    for (const [title, main, note] of [
      [
        "01　源码",
        current.sha.slice(0, 10),
        m.commit ? "与声明一致" : "未绑定提交",
      ],
      [
        "02　文件",
        m.artifact?.slice(0, 10) || "待归属",
        m.files + " 个文件或依赖",
      ],
      ["03　制品证据", m.assets + " 个组件", m.occurrences + " 处位置"],
      [
        "04　运行观测",
        r.matched ? r.matched + " 条" : "未知",
        "按身份字段匹配",
      ],
    ]) {
      const item = add(flow, "div");
      add(item, "small", title);
      add(item, "b", main);
      add(item, "small", note);
    }
    if (!m.ready || m.coverage !== "complete") {
      line(
        header,
        (!m.ready ? "仅清单视图，缺少可关联的构建身份或属于历史范围。" : "") +
          (m.coverage !== "complete" ? "覆盖不足，暂停差异和运行关联。" : ""),
        "atWarn",
      );
    } else
      line(
        header,
        "声明与报告字段相符。来源未经签名验证，静态命中不代表业务实际执行。",
      );
    for (const w of m.warnings) line(header, w, "atWarn");
    if (!m.assets)
      line(
        header,
        "没有检测到密码组件。请核对功能开关与实际执行结果。",
        "atWarn",
      );
    const info = add(header, "details");
    add(info, "summary", "查看构建声明与文件摘要");
    for (const [k, name] of Object.entries(fields))
      add(info, "code", name + "　" + val(m, k));
    for (const f of d.files)
      add(info, "code", (f.path || f.name) + "　" + (f.sha || "无摘要"));
    if (d.diff) {
      const diff = d.diff,
        box = add(root, "div", null, "atCard");
      add(box, "h3", "基准 → 当前构建");
      for (const k of diff.changed)
        add(box, "code", fields[k] + "　" + val(b, k) + " → " + val(m, k));
      if (diff.guards.length)
        line(box, "暂停比较 · " + diff.guards.join("、"), "atWarn");
      else {
        const count = (arr) => arr.reduce((n, v) => n + v.count, 0);
        add(
          box,
          "strong",
          "共同识别 " +
            diff.shared +
            "　新增识别 " +
            count(diff.added) +
            "　未再识别 " +
            count(diff.lost),
        );
        if (!diff.shared && !diff.added.length && !diff.lost.length)
          line(box, "两份清单均为空，无法判断功能是否变化。", "atWarn");
        else
          line(
            box,
            "按组件类型和名称统计。未再识别的项目保留原复核结论，不自动标记为已移除。",
          );
        if (diff.evidence.length) {
          const shifts = add(box, "details");
          add(
            shifts,
            "summary",
            "同名组件的证据变化 · " + diff.evidence.length,
          );
          for (const item of diff.evidence)
            add(
              shifts,
              "code",
              item.name +
                " · " +
                (kinds[item.kind] || item.kind) +
                "　" +
                item.before +
                " → " +
                item.after,
            );
        }
        for (const [name, items] of [
          ["新增识别", diff.added],
          ["未再识别", diff.lost],
        ])
          if (items.length) {
            const sub = add(box, "details");
            add(sub, "summary", name);
            line(sub, items.map((i) => i.name + " × " + i.count).join("、"));
          }
      }
    }
    const log = add(root, "details", null, "atCard");
    add(
      log,
      "summary",
      "运行证据　" +
        (r.matched || 0) +
        " 条匹配 · " +
        (r.missing || 0) +
        " 条信息不足 · " +
        (r.other || 0) +
        " 条身份不同",
    );
    line(
      log,
      "仅列出本项目已绑定服务的最近 100 条匹配记录。请在运行观测中提供提交、文件摘要、操作和算法。镜像另需平台 manifest 摘要。事件内容由上报方声明。",
    );
    for (const e of d.runtime.events)
      add(
        log,
        "code",
        [
          e.observed,
          e.env,
          e.service,
          e.route,
          e.operation,
          e.algorithm,
          e.trace,
          e.span,
        ]
          .filter(Boolean)
          .join(" · "),
      );
  }
  function explore(root, d) {
    const box = add(root, "div", null, "atCard");
    add(box, "h3", "从组件追到文件");
    const source = new Map();
    for (const h of rows)
      if (h.status !== "误报") {
        if (!source.has(h.effective)) source.set(h.effective, []);
        source.get(h.effective).push(h);
      }
    const list = d.assets.flatMap((a) =>
      (a.points.length
        ? a.points
        : [{ kind: "unknown", path: "未提供位置" }]
      ).map((p) => ({ ...p, name: a.name, type: a.type, ref: a.ref })),
    );
    const toolbar = add(box, "div", null, "atRow"),
      search = add(toolbar, "input");
    search.type = "search";
    search.placeholder = "搜索算法、文件、符号";
    search.setAttribute("aria-label", search.placeholder);
    const unique = (key) => Array.from(new Set(list.map((p) => p[key]))).sort();
    const alg = select(
      toolbar,
      "组件",
      [["全部组件", ""], ...unique("name").map((v) => [v, v])],
      "",
    );
    const kind = select(
      toolbar,
      "证据",
      [["全部类型", ""], ...unique("kind").map((v) => [kinds[v], v])],
      "",
    );
    const names = new Set(d.assets.map((a) => a.name));
    const sourceNames = [...source.keys()].filter(
      (n) => n && n !== "未知" && n !== "unknown",
    );
    const matched = sourceNames.filter((n) => names.has(n));
    const gaps = sourceNames.filter((n) => !names.has(n));
    if (d.meta.ready && gaps.length) {
      const gap = add(box, "details");
      add(gap, "summary", "源码有记录，制品未报同名组件 · " + gaps.length);
      line(
        gap,
        "请核对命名、编译开关、外部依赖与扫描覆盖。不能据此认定代码被裁剪。",
      );
      const picker = select(
          gap,
          "源码算法",
          gaps.map((n) => [n, n]),
          gaps[0],
        ),
        links = add(gap, "div");
      picker.onchange = () => {
        links.replaceChildren();
        for (const h of source.get(picker.value))
          act(
            links,
            h.path + ":" + h.line + " · " + h.symbol,
            () => review(h),
            "quiet",
          );
      };
      picker.onchange();
    }
    const note = line(
      box,
      "源码与报告有 " +
        matched.length +
        " 个同名算法。仅供回查，匹配强度不代表实现或执行。",
    );
    for (const n of matched.slice(0, 8))
      act(
        note,
        n,
        () => {
          alg.value = n;
          search.value = kind.value = "";
          draw();
        },
        "quiet",
      );
    const linked = add(box, "div"),
      body = add(box, "div"),
      footer = add(box, "div", null, "atRow");
    function draw(page = 1) {
      const q = search.value.toLowerCase();
      const view = list.filter(
        (p) =>
          (!alg.value || alg.value === p.name) &&
          (!kind.value || kind.value === p.kind) &&
          [p.symbol, p.path, p.name].join(" ").toLowerCase().includes(q),
      );
      const pages = Math.max(1, Math.ceil(view.length / 20));
      page = Math.min(pages, Math.max(1, Math.floor(page) || 1));
      linked.replaceChildren();
      body.replaceChildren();
      footer.replaceChildren();
      if (d.meta.ready && matched.includes(alg.value)) {
        const links = add(linked, "details");
        add(
          links,
          "summary",
          "查看同名源码位置 · " + source.get(alg.value).length,
        );
        for (const h of source.get(alg.value))
          act(
            links,
            h.path + ":" + h.line + " · " + h.symbol,
            () => review(h),
            "quiet",
          );
      }
      for (const p of view.slice((page - 1) * 20, page * 20)) {
        const row = add(body, "details", null, "atPoint"),
          s = add(row, "summary");
        const title = add(s, "b", p.name);
        if (p.symbol) add(title, "small", p.symbol);
        add(s, "span", kinds[p.kind]);
        add(s, "span", p.path);
        add(
          s,
          "small",
          { high: "高", medium: "中", low: "低" }[p.confidence] || "未知",
        );
        add(
          row,
          "code",
          "文件 · " +
            (p.sha || "无法唯一归属") +
            "　 /　" +
            (p.symbol || p.type),
        );
        add(row, "code", p.context || "无原始上下文");
        add(row, "code", p.ref);
      }
      add(
        footer,
        "small",
        view.length + " 条 · " + page + " / " + pages + " 页",
      );
      act(footer, "上一页", () => draw(page - 1)).disabled = page === 1;
      const jump = add(footer, "input");
      jump.type = "number";
      jump.min = 1;
      jump.max = pages;
      jump.value = page;
      jump.setAttribute("aria-label", "跳转页码");
      act(footer, "跳转", () => draw(Number(jump.value)));
      jump.onkeydown = (e) => {
        if (e.key === "Enter") draw(Number(jump.value));
      };
      act(footer, "下一页", () => draw(page + 1)).disabled = page === pages;
    }
    search.oninput = alg.onchange = kind.onchange = () => draw();
    draw();
  }
  trigger.onclick = open;
  return { close, sync };
})();
