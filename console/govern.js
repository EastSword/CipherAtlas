"use strict";
(() => {
  const dialog = $("#gov"),
    content = $("#gContent"),
    query = $("#gQuery");
  let data,
    gid,
    tab,
    chosen,
    epoch = 0,
    onlyOpen = false,
    focusAsset = null;
  const text = (v) => el("small", v);
  const when = (v) =>
    v ? new Date(v).toLocaleString("zh-CN", { hour12: false }) : "暂无观测";
  const badge = (v, kind = "") => el("span", v, "gTag " + kind);
  const action = (name, fn) => button(name, fn, "quiet admin");
  const join = (...items) => items.filter(Boolean).join(" · ");
  const key = (t) => t.env + "|" + t.trace;
  const short = (v) => v.slice(0, 10) + "…" + v.slice(-5);
  const assetName = (a) =>
    a.kind === "证书"
      ? a.info.subject || short(a.name)
      : a.name + " / " + a.version;
  const pending = (a) => !["使用中", "已登记", "已退役"].includes(a.status);
  const match = (...items) =>
    items.join(" ").toLowerCase().includes(query.value.trim().toLowerCase());
  const tabNames = {
    chains: "运行调用链",
    services: "关联服务",
    assets: "证书与密钥",
    tasks: "未完成任务",
  };
  const prompts = {
    chains: "搜索服务、接口、算法或 Trace ID",
    services: "搜索服务、项目或负责人",
    assets: "搜索资产、指纹、服务或状态",
    tasks: "搜索标题、责任人或任务状态",
  };
  const help = {
    chains:
      "实线按同一组织、环境和 Trace 的父子片段连接。源码候选仅按服务绑定、完整提交号与路由精确关联。TLS 套件和协商组分别记录。",
    services:
      "将环境中的服务名与仓库关联。项目转移或删除后会解除绑定，历史运行观测留在原组织。",
    assets:
      "到期提醒按 UTC 计算，提前 30 天提示。有效期不代表证书链可信。退役仅更新本机台账。",
    tasks:
      "任务按组织汇总。验收时需登记外部验证报告或变更单编号。候选来自当前清单，按是否属于测试或依赖目录排序。",
  };
  function placeholder(root, title, copy) {
    const empty = el("div", null, "gEmpty");
    empty.append(glyph("layers"), el("h3", title), el("p", copy, "hint"));
    root.append(empty);
    return empty;
  }
  function box(title, sub) {
    const node = el("div", null, "gInfo");
    node.append(el("b", title), text(sub));
    return node;
  }
  function openForm(sel, endpoint, prepare, after) {
    const form = $(sel);
    form.onsubmit = (e) => {
      e.preventDefault();
      busy(e.submitter, async () => {
        const payload = await prepare(Object.fromEntries(new FormData(form)));
        const reply = await api(endpoint, { org: gid, ...payload });
        form.closest("dialog").close();
        form.reset();
        await after(reply);
      });
    };
    form.closest("dialog").showModal();
  }
  async function refresh(page, search = "") {
    const request = ++epoch,
      group = gid;
    const res = await api("govern/" + group);
    if (request !== epoch || gid !== group) return;
    data = res;
    $("#govOrg").textContent = groups.find((g) => g.id === gid)?.name || "";
    if (!dialog.open) dialog.showModal();
    selectPage(
      page ||
        (data.traces.length
          ? "chains"
          : data.assets.length
            ? "assets"
            : "tasks"),
      search,
    );
  }
  dialog.addEventListener("reviewed", () => {
    if (dialog.open) refresh(tab, query.value).catch((e) => alert(e.message));
  });
  $("#govOpen").prepend(glyph("layers"));
  $("#govOpen").onclick = (e) =>
    busy(e.currentTarget, async () => {
      gid = orgId;
      chosen = null;
      await refresh();
    });
  function selectPage(name, search = "", asset = null) {
    focusAsset = asset;
    tab = name;
    onlyOpen = false;
    query.value = search;
    query.placeholder = prompts[tab];
    for (const b of document.querySelectorAll("#gTabs button"))
      b.setAttribute("aria-pressed", String(b.dataset.page === tab));
    $("#assetOpen").hidden = tab !== "assets";
    $("#gHint").textContent = help[tab];
    const cards = $("#gCards");
    cards.replaceChildren();
    const nLate = data.tasks.filter((t) => t.late).length;
    const indicators = [
      [
        "chains",
        data.traces.length,
        data.traces.filter((t) => t.services > 1).length + " 条跨服务",
        "link",
      ],
      [
        "services",
        data.services.length,
        data.services.filter((s) => !s.url).length + " 个未绑定",
        "stack",
      ],
      [
        "assets",
        data.assets.length,
        data.assets.filter(pending).length + " 项需关注",
        "key",
      ],
      [
        "tasks",
        data.tasks.filter((t) => t.state !== "已完成").length,
        nLate + " 项逾期",
        "clock",
      ],
    ];
    for (const [id, n, hint, icon] of indicators) {
      const b = button(
        "",
        () => {
          selectPage(id);
          if (id === "tasks") {
            onlyOpen = true;
            renderPage();
          }
        },
        "gMetric",
      );
      b.append(glyph(icon), text(tabNames[id]), el("b", n), text(hint));
      cards.append(b);
    }
    renderPage();
  }
  for (const b of document.querySelectorAll("#gTabs button"))
    b.onclick = () => selectPage(b.dataset.page);
  query.oninput = () => {
    focusAsset = null;
    $("#gHint").textContent = help[tab];
    renderPage();
  };
  function renderPage() {
    ++epoch;
    content.replaceChildren();
    content.scrollTop = 0;
    if (tab === "chains") return chains();
    if (tab === "tasks") return tasks();
    let found = 0;
    const entries = tab === "assets" ? data.assets : data.services;
    for (const item of entries) {
      if (focusAsset ? item.id !== focusAsset.id : !match(JSON.stringify(item)))
        continue;
      if (tab === "assets") assetRow(item);
      else {
        const line = el("div", null, "gRow");
        line.append(
          badge(item.env),
          box(
            item.service,
            join(item.owner || "待分配", item.total + " 条观测"),
          ),
          box(item.url ? label(item.url) : "尚未关联", when(item.last)),
          action(item.url ? "编辑关联" : "关联项目", () => bind(item)),
        );
        content.append(line);
      }
      found++;
    }
    if (!found)
      placeholder(
        content,
        entries.length
          ? "未找到匹配项"
          : tab === "assets"
            ? "还没有登记证书或密钥"
            : "还没有发现运行服务",
        entries.length
          ? "请调整搜索条件。"
          : tab === "assets"
            ? "可登记公钥证书、密钥版本，或从观测记录中自动发现。"
            : "导入脱敏观测后，在此把服务绑定到组织中的项目。",
      );
  }
  function chains() {
    const traces = data.traces.filter((t) =>
      focusAsset
        ? t.uses.some(
            ([id, name]) => id === focusAsset.id && name === query.value,
          )
        : match(t.trace, t.env, t.names, t.algorithms, t.suites, t.routes),
    );
    if (focusAsset)
      $("#gHint").textContent =
        "仅显示 " +
        focusAsset.env +
        " 环境中 " +
        query.value +
        " 使用 " +
        assetName(focusAsset) +
        " 的调用链。点击上方「调用链」清除筛选。";
    if (!traces.length) {
      const hint = data.traces.length
        ? "调整搜索条件后重试。"
        : "从已有 TLS 连接提取握手结果，或导入脱敏后的链路记录。可先下载三段式示例查看所需字段。";
      const empty = placeholder(
        content,
        data.traces.length ? "未找到调用链" : "等待第一条运行记录",
        hint,
      );
      empty.append(button("下载示例 JSON", sample, "plain"));
      return;
    }
    const layout = el("div", null, "gSplit"),
      list = el("div", null, "gTraces"),
      tree = el("div", null, "gTree");
    layout.append(list, tree);
    content.append(layout);
    let active = traces.find((t) => key(t) === chosen) || traces[0];
    function select(t) {
      chosen = key(t);
      for (const btn of list.children)
        btn.setAttribute("aria-pressed", String(btn.dataset.key === chosen));
      loadTree(t, tree).catch((err) => (tree.textContent = err.message));
    }
    for (const t of traces) {
      const b = button("", () => select(t), "gTrace");
      b.dataset.key = key(t);
      b.title = t.trace;
      b.append(
        el("b", t.names.join(" / ")),
        text(join(t.env, t.total + " 个片段", short(t.trace))),
        text(when(t.last)),
      );
      list.append(b);
    }
    select(active);
  }
  async function loadTree(t, tree) {
    const request = ++epoch;
    tree.textContent = "正在读取观测…";
    const records = await api("trace", {
      org: gid,
      trace: t.trace,
      env: t.env,
    });
    if (request !== epoch) return;
    const byId = new Map(records.map((r) => [r.span, r]));
    const children = new Map();
    for (const r of records) {
      const parent = byId.has(r.parent) ? r.parent : "";
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(r);
    }
    const head = el("div", null, "gChainTitle");
    head.append(
      badge(t.env),
      el("code", t.trace),
      text(t.services + " 个服务"),
    );
    tree.replaceChildren(head);
    tree.scrollTop = 0;
    function branch(r, depth) {
      const node = el("div", null, "gBranch"),
        body = el("div", null, "gEvent"),
        title = el("div", null, "row");
      title.append(el("b", r.service), text(when(r.observed)));
      if (r.parent && !byId.has(r.parent))
        title.append(badge("父片段未导入", "warn"));
      title.append(
        action("创建任务", () =>
          createTask(
            "event",
            r.id,
            join(r.service, r.route, r.algorithm || r.suite),
          ),
        ),
      );
      body.append(title);
      if (r.route) body.append(el("code", r.route));
      const facts = el("div", null, "gFacts");
      for (const fact of [
        r.operation,
        r.algorithm,
        r.tls,
        r.suite,
        r.group && "协商组 " + r.group,
      ])
        if (fact) facts.append(badge(fact, "fact"));
      for (const id of r.assets) {
        const a = data.assets.find((v) => v.id === id);
        if (a)
          facts.append(
            button(
              assetName(a),
              () => selectPage("assets", assetName(a), a),
              "gLink",
            ),
          );
      }
      if (facts.children.length) body.append(facts);
      if (r.artifact || r.manifest) {
        const identity = el("details");
        identity.append(el("summary", "运行制品标识"));
        for (const [name, value] of [
          ["提交", r.commit],
          ["文件", r.artifact],
          ["平台 manifest", r.manifest],
        ]) {
          if (value) identity.append(el("p", name + " · " + value));
        }
        body.append(identity);
      }
      if (r.links.length) {
        const locations = el("details");
        locations.append(
          el(
            "summary",
            "源码候选 · " + r.links.length + " 条 · " + r.commit.slice(0, 10),
          ),
        );
        for (const link of r.links)
          locations.append(
            button(
              join(link.effective, link.path + ":" + link.line),
              async () => {
                const all = await api("run/" + link.run);
                const hit = all.find((h) => h.id === link.id);
                if (!hit) return alert("来源已变更，请刷新");
                await review({ ...hit, url: r.url });
              },
              "quiet",
            ),
          );
        body.append(locations);
      } else if (!r.url)
        body.append(
          action("关联源码项目", () =>
            bind(
              data.services.find(
                (s) => s.env === r.env && s.service === r.service,
              ),
            ),
          ),
        );
      else
        body.append(
          text(
            join(
              label(r.url),
              !r.commit
                ? "未提供提交号"
                : !r.route
                  ? "未提供路由"
                  : r.commit.slice(0, 10) + " 未匹配源码路由",
            ),
          ),
        );
      node.append(body);
      if (depth > 5) node.classList.add("gFlat");
      for (const child of children.get(r.span) || [])
        node.append(branch(child, depth + 1));
      return node;
    }
    for (const root of children.get("") || []) tree.append(branch(root, 0));
  }
  function bind(item) {
    $("#bindLabel").textContent = join(item.env, item.service);
    const select = field("#bindForm", "url");
    const projects = new Set(
      runs.filter((r) => r.org === gid).map((r) => r.url),
    );
    options(select, [
      ["未绑定", ""],
      ...[...projects].map((url) => [
        new URL(url).host + "/" + label(url),
        url,
      ]),
    ]);
    select.value = item.url || "";
    field("#bindForm", "owner").value = item.owner || "";
    openForm(
      "#bindForm",
      "bind",
      (x) => ({ ...x, env: item.env, service: item.service }),
      () => refresh(tab),
    );
  }
  function assetRow(a) {
    const block = el("details", null, "gBlock"),
      line = el("summary", null, "gRow");
    line.append(
      badge(a.kind),
      box(
        assetName(a),
        join(a.env, a.algorithm || "算法待补", a.owner || "待分配"),
      ),
      box(a.due || "未设日期", a.kind === "证书" ? "证书到期日" : "轮换日期"),
      badge(a.status, pending(a) ? "warn" : "fact"),
      glyph("down"),
    );
    const info = el("div", null, "gInside");
    if (a.kind === "证书") {
      for (const [k, v] of [
        ["SHA-256 指纹", a.name],
        ["证书主体", a.info.subject],
        ["签发者", a.info.issuer],
        ["公钥指纹", a.info.publicKey],
        ["签名算法 OID", a.info.signature],
        ["有效期至", a.info.expires],
        ["密钥位数", a.info.bits],
      ])
        if (v) info.append(el("p", k + "　" + v));
    }
    info.append(el("p", join(a.total + " 条观测", "最近使用 " + when(a.last))));
    if (a.retired)
      info.append(
        el(
          "p",
          join(
            "退役 " + when(a.retired),
            a.replacement && "替代资产 #" + a.replacement,
          ),
        ),
      );
    for (const s of a.services)
      info.append(
        button(
          join(s.service, s.total + " 次", when(s.last)),
          () => selectPage("chains", s.service, a),
          "quiet",
        ),
      );
    const tools = el("div", null, "row");
    if (!a.retired)
      tools.append(
        action("更新登记", () => editAsset(a)),
        action("记录退役", () => retire(a)),
      );
    tools.append(
      action("创建迁移任务", () =>
        createTask("asset", a.id, join(a.kind, assetName(a)), a.owner),
      ),
    );
    info.append(tools);
    block.append(line, info);
    content.append(block);
  }
  function editAsset(a) {
    const f = $("#assetForm");
    f.reset();
    const kind = field("#assetForm", "kind");
    kind.disabled = !!a;
    for (const k of ["env", "name", "version"])
      field("#assetForm", k).disabled = !!a;
    if (a)
      for (const k of [
        "env",
        "kind",
        "owner",
        "name",
        "version",
        "algorithm",
        "due",
      ])
        field("#assetForm", k).value = a[k];
    kind.onchange = () => {
      const isKey = kind.value === "密钥";
      $("#keyBox").hidden = !isKey;
      $("#pemBox").hidden = isKey || !!a?.info.expires;
      $("#pemFile").required = !isKey && !a;
      for (const k of ["name", "version", "due", "algorithm"])
        field("#assetForm", k).required = isKey;
    };
    kind.onchange();
    openForm(
      "#assetForm",
      "material",
      async (x) => {
        if (a)
          x = {
            id: a.id,
            rev: a.rev,
            owner: x.owner,
            algorithm: x.algorithm,
            due: x.due,
          };
        if (kind.value === "证书" && (!a || $("#pemFile").files.length)) {
          const file = $("#pemFile").files[0];
          if (file.size > 65536) throw Error("证书过大");
          x.pem = await file.text();
          if (
            !/^\s*-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n ]+-----END CERTIFICATE-----\s*$/.test(
              x.pem,
            )
          )
            throw Error("请仅选择单张 PEM 公钥证书");
        }
        return x;
      },
      () => refresh("assets"),
    );
  }
  $("#assetOpen").onclick = () => editAsset(null);
  function retire(a) {
    $("#retireName").textContent = assetName(a);
    const others = data.assets.filter(
      (b) =>
        !b.retired &&
        ["使用中", "已登记", "待轮换", "即将到期"].includes(b.status) &&
        b.id !== a.id &&
        a.env === b.env &&
        a.kind === b.kind &&
        (a.kind === "证书" || a.name === b.name),
    );
    options(field("#retireForm", "replacement"), [
      ["不指定替代资产", ""],
      ...others.map((b) => [assetName(b) + " #" + b.id, b.id]),
    ]);
    openForm(
      "#retireForm",
      "retire",
      (x) => ({ ...x, id: a.id, rev: a.rev }),
      () => refresh("assets"),
    );
  }
  function tasks() {
    const header = el("div", null, "row workHead");
    header.append(
      el("h3", "迁移任务"),
      button(
        onlyOpen ? "查看全部" : "仅未完成",
        () => {
          onlyOpen = !onlyOpen;
          renderPage();
        },
        "quiet",
      ),
    );
    content.append(header);
    const visible = data.tasks.filter(
      (t) =>
        (!onlyOpen || t.state !== "已完成") &&
        match(t.title, t.owner, t.state, t.id, t.path),
    );
    if (!visible.length)
      content.append(
        el(
          "p",
          data.tasks.length
            ? "没有符合条件的任务。"
            : "可从源码候选、调用链或资产登记创建任务。",
          "hint",
        ),
      );
    for (const t of visible) {
      const block = el("details", null, "gBlock"),
        head = el("summary", null, "gRow");
      const source =
        t.kind === "hit"
          ? join("扫描 #" + t.run, t.effective, t.path + ":" + t.line)
          : t.kind === "asset"
            ? "资产 #" + t.target
            : "运行片段 #" + t.target;
      head.append(
        badge("#" + t.id),
        box(t.title, source),
        box(t.owner, t.due + (t.late ? " · 逾期" : "")),
        badge(t.state, t.late ? "warn" : t.state === "已完成" ? "fact" : ""),
        glyph("down"),
      );
      const timeline = el("div", null, "gInside");
      const tools = el("div", null, "row");
      if (t.kind === "asset")
        tools.append(
          button(
            "查看关联资产",
            () => {
              const a = data.assets.find((a) => a.id === t.target);
              if (a) selectPage("assets", assetName(a), a);
            },
            "quiet",
          ),
        );
      if (t.kind === "event")
        tools.append(
          button(
            "查看调用链",
            () => {
              chosen = key(t);
              selectPage("chains", t.trace);
            },
            "quiet",
          ),
        );
      if (t.kind === "hit")
        tools.append(
          button(
            "查看源码",
            async () => {
              const r = (await api("run/" + t.run)).find(
                (x) => x.id === t.target,
              );
              if (r)
                await review({
                  ...r,
                  url: runs.find((x) => x.id === t.run)?.url,
                });
            },
            "quiet",
          ),
        );
      tools.append(
        action(t.state === "已完成" ? "重新打开" : "更新进度", () => step(t)),
      );
      timeline.append(tools);
      for (const h of t.history) {
        const detail = el("div", null, "gStep");
        detail.append(
          el("b", h.state),
          text(join(h.actor, when(h.changed))),
          el("p", h.note),
        );
        if (h.proof) detail.append(badge("验证依据 " + h.proof, "fact"));
        timeline.append(detail);
      }
      block.append(head, timeline);
      content.append(block);
    }
    const skip = new Set(
      data.tasks.filter((t) => t.kind === "hit").map((t) => t.target),
    );
    const candidates = rows
      .filter(
        (r) =>
          r.status !== "误报" &&
          !skip.has(r.id) &&
          r.policies?.some((p) => p.status === "violation") &&
          match(r.effective, r.symbol, r.path, r.url, r.function?.name),
      )
      .sort(
        (a, b) =>
          Number(isTest(a) || isVendor(a)) - Number(isTest(b) || isVendor(b)),
      );
    if (candidates.length) {
      const scope = current.url ? label(current.url) : "组织最近成功版本";
      const h = el("div", null, "row workHead");
      h.append(el("h3", "源码候选 · " + candidates.length), text(scope));
      content.append(h);
      let n = 0;
      function more() {
        for (const r of candidates.slice(n, n + 20)) {
          const item = el("div", null, "gRow");
          const rules = r.policies
            .filter((p) => p.status === "violation")
            .map((p) => policies[p.policy] || p.policy);
          item.append(
            badge(r.effective),
            box(
              join(r.function?.name, r.symbol, r.usage),
              join(label(r.url || current.url), r.path + ":" + r.line),
            ),
            box(
              rules.join(" / "),
              isVendor(r) ? "依赖目录" : isTest(r) ? "测试路径" : "业务路径",
            ),
            button("核对", () => review(r), "quiet"),
            action("创建任务", () => hitTask(r)),
          );
          content.append(item);
        }
        n += 20;
        if (n < candidates.length) {
          const next = button(
            "显示更多",
            () => {
              next.remove();
              more();
            },
            "quiet",
          );
          content.append(next);
        }
      }
      more();
    }
  }
  function hitTask(r) {
    createTask("hit", r.id, join(r.effective, r.symbol, r.path + ":" + r.line));
  }
  $("#issueHit").onclick = () => {
    gid = orgId;
    hitTask(selected);
  };
  function createTask(kind, target, source, owner = "") {
    $("#taskSource").textContent = source;
    $("#taskForm").reset();
    field("#taskForm", "title").value = ("迁移评估 · " + source).slice(0, 160);
    field("#taskForm", "owner").value = owner || "";
    openForm(
      "#taskForm",
      "task",
      (x) => ({ ...x, kind, target }),
      async () => {
        for (const id of ["#review", "#treeDialog"])
          if ($(id).open) $(id).close();
        await refresh("tasks");
      },
    );
  }
  function step(t) {
    $("#stepName").textContent = "#" + t.id + " · " + t.title;
    $("#stepForm").reset();
    const state = field("#stepForm", "state");
    options(
      state,
      t.next.map((s) => [s, s]),
    );
    state.onchange = () =>
      (field("#stepForm", "proof").required = state.value === "已完成");
    state.onchange();
    openForm(
      "#stepForm",
      "advance",
      (x) => ({ ...x, id: t.id, rev: t.rev }),
      () => refresh("tasks"),
    );
  }
  function sample() {
    const ids = ["10", "20", "30"].map((s) => s.repeat(8));
    const sampleTrace = crypto.randomUUID().replaceAll("-", "");
    const entries = ["gateway", "payments", "ledger"].map((service, i) => ({
      service,
      env: "demo",
      trace: sampleTrace,
      span: ids[i],
      parent: ids[i - 1],
      time: new Date(Date.now() - 3000 + i * 1000).toISOString(),
      route: ["POST /orders", "POST /orders/sign", "POST /entries"][i],
      ...[
        { operation: "tls", tls: "TLSv1.3", suite: "TLS_AES_128_GCM_SHA256" },
        {
          operation: "sign",
          algorithm: "RSA",
          key: "order-sign",
          version: "v1",
        },
        { operation: "hash", algorithm: "SHA-256" },
      ][i],
    }));
    const link = el("a");
    link.href = URL.createObjectURL(
      new Blob([JSON.stringify(entries, null, 2)], {
        type: "application/json",
      }),
    );
    link.download = "atlas-example.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 3000);
  }
  $("#obsExample").onclick = sample;
  $("#obsFile").onchange = async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    $("#obsText").value = "";
    if (f.size > 480000) return alert("请分批导入，每批不超过 480 KB");
    $("#obsText").value = await f.text();
  };
  $("#observeDialog").onclose = () => $("#observeForm").reset();
  $("#eventOpen").onclick = () =>
    openForm(
      "#observeForm",
      "observe",
      () => {
        const input = $("#obsText").value;
        if (/PRIVATE KEY|github_pat_|glpat-|Bearer /i.test(input))
          throw Error("文件可能包含敏感信息，已停止导入");
        let records;
        try {
          records = JSON.parse(input);
        } catch {
          throw Error("请输入有效的 JSON 数组");
        }
        const allow = new Set(
          "trace span parent env service time route commit artifact manifest operation algorithm tls suite group key version cert pem".split(
            " ",
          ),
        );
        if (
          !Array.isArray(records) ||
          records.some(
            (r) =>
              !r ||
              typeof r !== "object" ||
              Object.keys(r).some((k) => !allow.has(k)),
          )
        )
          throw Error("文件含未允许的字段，请先用转换脚本提取脱敏元数据");
        if (new Blob([JSON.stringify(records)]).size > 480000)
          throw Error("请分批导入，每批不超过 480 KB");
        return { records };
      },
      async (result) => {
        chosen = null;
        await refresh("chains");
        $("#gHint").textContent =
          "已新增 " +
          result.inserted +
          " 条，忽略重复 " +
          result.duplicates +
          " 条。" +
          help.chains;
      },
    );
})();
