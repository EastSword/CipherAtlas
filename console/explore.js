"use strict";

const isVendor = (r) =>
  /(^|\/)(vendor|node_modules|third[_-]?party|external|deps|\.venv|site-packages)\//i.test(
    r.path,
  );
function inScope(r, scope) {
  switch (scope) {
    case 1:
      return !isTest(r);
    case 2:
      return isTest(r);
    case 3:
      return !isTest(r) && !isVendor(r);
    case 4:
      return isVendor(r);
    default:
      return true;
  }
}
function searchMatch(r, q) {
  return (
    !q ||
    [
      r.url || current.url,
      r.path,
      r.symbol,
      r.lib,
      r.module,
      r.effective,
      r.note,
      r.function?.name,
      r.op,
      ...(r.routes || []).flatMap((v) => [
        v.route,
        ...v.chain.map((c) => c.name),
      ]),
      ...(r.callers || []).map((x) => x.name),
    ]
      .join(" ")
      .toLowerCase()
      .includes(q)
  );
}
const policies = {
  legacy: "旧算法",
  "quantum-vulnerable": "后量子迁移",
  "ecc-128": "ECC-128",
};
const flagged = (r, policy) =>
  r.policies?.some((p) =>
    policy === "待判定"
      ? p.status === "unknown"
      : p.status === "violation" && p.policy === policy,
  );
let drillType = "",
  policyFilter = "";
function resetDrill() {
  $("#q").value = "";
  rankFilter = "";
  drillType = "";
  policyFilter = "";
  for (const sel of ["#alg", "#status", "#confidence", "#usage"])
    $(sel).selectedIndex = 0;
  page = 0;
}
function matchesDrill(r) {
  return (
    (!drillType || r.status !== "误报") &&
    (!policyFilter || flagged(r, policyFilter)) &&
    (!$("#usage").value || r.usage === $("#usage").value) &&
    (!$("#confidence").value || r.confidence === $("#confidence").value)
  );
}
function goPage(n) {
  page = n;
  render();
  $("#pageNo").value = page + 1;
  $("#reviewTitle").scrollIntoView({ block: "start" });
}
$("#jumpPage").onsubmit = (e) => {
  e.preventDefault();
  goPage(Number($("#pageNo").value) - 1);
};
$("#clearFilters").onclick = () => {
  resetDrill();
  $("#scope").selectedIndex = 0;
  render();
};
function drill(type, value) {
  resetDrill();
  drillType = type;
  if (type === "算法") $("#alg").value = value;
  if (type === "排行") rankFilter = value;
  if (type === "状态") $("#status").value = value;
  if (type === "策略") policyFilter = value;
  goPage(0);
}
function clickableMetric(name, num, valid) {
  const tile = metric(name, num);
  const click = button(
    "",
    () => {
      switch (name) {
        case "算法 / 模式":
        case "涉及项目":
          return breakdown(name, valid);
        case "算法未知":
          return drill("算法", "未知");
        case "待复核":
          return drill("状态", name);
        default:
          drill("全部");
      }
    },
    "tileOpen",
  );
  click.setAttribute("aria-label", name + "，" + num + "，查看明细");
  click.title = "查看" + name + "明细";
  click.disabled = !num;
  tile.append(click);
  return tile;
}
function breakdown(name, valid) {
  const alg = name === "算法 / 模式",
    map = new Map();
  for (const r of valid) {
    const key = alg ? r.effective : r.url;
    if (alg && key === "未知") continue;
    map.set(key, (map.get(key) || 0) + 1);
  }
  $("#breakTitle").textContent = name + " · " + map.size;
  const input = $("#breakSearch");
  input.value = "";
  const sorted = [...map].sort((a, b) => b[1] - a[1]);
  input.oninput = () => {
    const items = sorted.filter(([k]) =>
      k.toLowerCase().includes(input.value.trim().toLowerCase()),
    );
    $("#breakList").replaceChildren(
      ...items.map(([k, n]) => {
        const b = button(
          "",
          () => {
            $("#breakout").close();
            drill(alg ? "算法" : "排行", k);
          },
          "bucket",
        );
        b.append(el("span", alg ? k : label(k)), el("small", n + " 条 ›"));
        b.title = k;
        return b;
      }),
    );
    if (!items.length) $("#breakList").append(el("p", "没有匹配项", "hint"));
  };
  input.oninput();
  $("#breakout").showModal();
}
function showSignals(valid) {
  const dock = $("#signals");
  dock.replaceChildren();
  const add = (name, n, fn, cls = "") => {
    const b = button(name, fn, "signal " + cls);
    b.append(el("b", formatCount(n)));
    b.disabled = !n;
    dock.append(b);
  };
  add(
    "自动确认",
    valid.filter((r) => r.status === "自动确认").length,
    () => drill("状态", "自动确认"),
    "positive",
  );
  for (const [id, name] of Object.entries({
    ...policies,
    待判定: "策略待定",
  })) {
    const count = valid.filter((r) => flagged(r, id)).length;
    if (count)
      add(
        name,
        count,
        () => drill("策略", id),
        id === "待判定" ? "" : "notice",
      );
  }
  const scope = $("#scope");
  const own = scope.selectedIndex === 3;
  const action = $("#scopeAction");
  action.textContent = own ? "恢复全部路径" : "仅看业务源码";
  action.onclick = () => {
    scope.selectedIndex = own ? 0 : 3;
    resetDrill();
    render();
  };
  const tags = [
    drillType && "排除误报",
    policyFilter && (policies[policyFilter] || "策略待定"),
    rankFilter && (current.url ? rankFilter : label(rankFilter)),
  ].filter(Boolean);
  $("#applied").textContent = tags.join(" · ");
  $("#clearFilters").hidden =
    !tags.length &&
    !["#q", "#alg", "#usage", "#confidence", "#scope", "#status"].some((s) =>
      s === "#q" ? $(s).value : $(s).selectedIndex > 0,
    );
  $("#treeOpen").disabled = !valid.length;
  $("#treeOpen").onclick = () => openTree(null, valid);
  for (const b of document.querySelectorAll(".nativeDoc"))
    b.hidden = !current.url || current.state !== "完成";
}
$("#treeOpen").prepend(glyph("layers"));
function showProof(r) {
  const box = $("#proof");
  box.replaceChildren(
    el(
      "b",
      r.confidence ? "算法原判 · " + r.confidence + "置信" : "暂无置信判定",
    ),
    el("p", r.reason || "历史扫描缺少证据"),
  );
  const facts = [
    r.assetType,
    r.usage,
    r.keySize && "密钥位数 " + r.keySize,
    r.function && r.function.name + "()",
  ].filter(Boolean);
  if (facts.length) box.append(el("p", facts.join(" · ")));
  for (const src of r.sources || [])
    box.append(
      el(
        "p",
        src.role + " 来源 · " + src.path + ":" + src.line + ":" + src.col,
      ),
    );
  for (const p of r.policies || []) {
    const names = p.rules.map((t) => t.id).join("、");
    box.append(
      el(
        "p",
        (policies[p.policy] || p.policy) +
          (p.status === "unknown" ? " · 待判定 · " : " · 命中 · ") +
          names,
        p.status === "violation" ? "attention" : "",
      ),
    );
  }
  if (r.policies?.length)
    box.append(el("small", "策略按引擎原判评估，与算法置信度、人工修订分开。"));
}
for (const type of ["cbom", "sarif"]) {
  const control = $("#" + type);
  control.onclick = () =>
    busy(control, async () => {
      const id = current.id;
      const doc = await api("export", { kind: type, ids: [id] });
      const a = el("a");
      a.href = URL.createObjectURL(
        new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" }),
      );
      a.download =
        "CipherAtlas-" + id + "." + type + (type === "cbom" ? ".json" : "");
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    });
}

function functionKey(r) {
  return JSON.stringify([
    r.run,
    r.path,
    r.function?.line,
    r.function?.offset,
    r.function?.name,
  ]);
}
function openTree(start, valid) {
  const items =
    valid ||
    rows.filter(
      (r) => r.status !== "误报" && inScope(r, $("#scope").selectedIndex),
    );
  const funcs = new Map();
  for (const r of items) {
    const key = functionKey(r);
    if (!funcs.has(key)) funcs.set(key, []);
    funcs.get(key).push(r);
  }
  const mode = $("#treeMode"),
    q = $("#treeQuery"),
    roots = $("#roots"),
    branches = $("#branches");
  mode.value = start ? "function" : "algorithm";
  q.value = "";
  let selectedKey = start ? functionKey(start) : null;
  function build() {
    const groups = new Map();
    const query = q.value.trim().toLowerCase();
    function add(key, title, subset) {
      if (!groups.has(key)) groups.set(key, { title, functions: [] });
      groups.get(key).functions.push(subset);
    }
    for (const hits of funcs.values()) {
      const first = hits[0];
      const names = [...new Set(hits.map((r) => r.effective))];
      if (query && !hits.some((r) => searchMatch(r, query))) continue;
      switch (mode.value) {
        case "function":
          add(functionKey(first), first.function?.name || first.path, hits);
          break;
        case "api":
          for (const method of new Set(
            hits.map((h) => (h.module || h.lib) + " · " + h.symbol),
          ))
            add(method, method, hits);
          break;
        case "route":
          for (const route of new Set((first.routes || []).map((t) => t.route)))
            add(route, route, hits);
          break;
        case "combination": {
          const calls = [
            ...new Set(
              hits
                .filter((h) => h.usage === "调用" && h.effective !== "未知")
                .map((h) => h.effective),
            ),
          ].sort();
          if (first.function && calls.length > 1)
            add(JSON.stringify(calls), calls.join(" + "), hits);
          break;
        }
        default:
          for (const a of names) add(a, a, hits);
      }
    }
    const sorted = [...groups].sort(
      (a, b) => b[1].functions.length - a[1].functions.length,
    );
    if (!groups.has(selectedKey)) selectedKey = sorted[0]?.[0];
    $("#treeStat").textContent =
      sorted.length + " 组 · " + $("#scope").selectedOptions[0].textContent;
    roots.replaceChildren();
    branches.replaceChildren();
    if (!sorted.length) {
      branches.append(
        el(
          "p",
          query
            ? "找不到匹配项"
            : mode.value === "route"
              ? "未解析到静态 HTTP 注册路径。可按函数查看密码 API 与候选调用方。"
              : "没有匹配的函数组合。仅同一函数内两种及以上已知算法的调用计入。",
          "noResults",
        ),
      );
      return;
    }
    const paint = () => {
      const { title, functions } = groups.get(selectedKey);
      const top = el("div", null, "branchTop");
      top.append(
        glyph("layers"),
        el("b", title),
        el("small", functions.length + " 个位置"),
      );
      branches.replaceChildren(top);
      let shown = 0;
      function more() {
        const part = functions.slice(shown, shown + 30);
        for (const hits of part)
          branches.append(
            treeBranch(hits, mode.value, selectedKey, shown++ === 0),
          );
        if (shown < functions.length) {
          const b = button(
            "再显示 " + Math.min(30, functions.length - shown) + " 组",
            () => {
              b.remove();
              more();
            },
            "quiet",
          );
          branches.append(b);
        }
      }
      more();
      branches.scrollTop = 0;
    };
    for (const [key, { title, functions }] of sorted) {
      const b = button(
        "",
        () => {
          selectedKey = key;
          roots
            .querySelector("[aria-pressed=true]")
            ?.setAttribute("aria-pressed", "false");
          b.setAttribute("aria-pressed", "true");
          paint();
        },
        "bucket",
      );
      b.setAttribute("aria-pressed", String(key === selectedKey));
      b.append(
        el("span", title),
        el(
          "small",
          mode.value === "function"
            ? functions[0].length + " 条"
            : String(functions.length),
        ),
      );
      if (mode.value === "function")
        b.append(
          el(
            "small",
            functions[0][0].path + ":" + (functions[0][0].function?.line || 1),
          ),
        );
      b.title = title;
      roots.append(b);
    }
    paint();
  }
  mode.onchange = () => {
    selectedKey = null;
    build();
  };
  q.oninput = build;
  build();
  $("#treeDialog").showModal();
  roots
    .querySelector("[aria-pressed=true]")
    ?.scrollIntoView({ block: "nearest", inline: "nearest" });
}
function treeBranch(hits, mode, key, first) {
  const r = hits[0];
  const branch = el("details", null, "branch"),
    head = el("summary");
  branch.open = first;
  const context = el("div");
  context.append(
    el("b", r.function?.name || "文件级 / 未定位函数"),
    el(
      "small",
      (r.url ? label(r.url) + " · " : "") +
        r.path +
        (r.function ? ":" + r.function.line : ""),
    ),
  );
  const labels = el("div", null, "pair");
  const names = [...new Set(hits.map((x) => x.effective))];
  for (const a of names.slice(0, 5))
    labels.append(
      el("span", a, mode === "algorithm" && a === key ? "selectedAlg" : ""),
    );
  if (names.length > 5) labels.append(el("span", "+" + (names.length - 5)));
  head.append(glyph("down"), context, labels);
  branch.append(head);
  const content = el("div", null, "limbs");
  function draw() {
    if (content.childElementCount) return;
    for (const t of r.routes || []) {
      if (mode === "route" && t.route !== key) continue;
      const route = el("div", null, "trace");
      route.append(
        el("b", t.route),
        el("span", t.chain.map((x) => x.name).join(" → ")),
        el("small", t.file + ":" + t.line),
      );
      route.title = t.chain.map((x) => x.file + ":" + x.line).join(" → ");
      content.append(route);
    }
    if (r.callers?.length)
      content.append(
        el(
          "p",
          "候选调用方 · " +
            r.callers
              .map((c) => c.name + " (" + c.file + ":" + c.line + ")")
              .join("、"),
          "hint",
        ),
      );
    for (const hit of hits) {
      const b = button(
        "",
        () => {
          review(hit);
        },
        "leaf",
      );
      b.append(
        el("b", hit.effective),
        el("code", (hit.module || hit.lib) + " · " + hit.symbol),
        el(
          "small",
          [hit.usage, hit.op !== "—" ? hit.op : "", "L" + hit.line]
            .filter(Boolean)
            .join(" · "),
        ),
      );
      if (
        mode === "api" &&
        key === (hit.module || hit.lib) + " · " + hit.symbol
      )
        b.classList.add("primaryCall");
      for (const src of hit.sources || []) {
        const parent = hits.find(
          (x) =>
            x.path === src.path &&
            x.line === src.line &&
            x.col === src.col &&
            x.id !== hit.id,
        );
        const where =
          src.path === hit.path
            ? "L" + src.line + ":" + src.col
            : src.path + ":" + src.line;
        b.append(
          el(
            "small",
            src.role +
              " ← " +
              (parent
                ? (parent.module || parent.lib) + "." + parent.symbol + " · "
                : "") +
              where,
            "argument",
          ),
        );
      }
      content.append(b);
    }
  }
  branch.ontoggle = () => {
    if (branch.open) draw();
  };
  if (first) draw();
  branch.append(content);
  return branch;
}

// Priorities use all business paths in the selected scope, independently of list filters.
const priorities = $("#priorities");
let category = 0;
function queues() {
  const result = [[], [], []];
  for (const r of rows) {
    if (!inScope(r, 3) || r.status === "误报") continue;
    const rules = (r.policies || [])
      .filter((p) => p.status === "violation")
      .map((p) => policies[p.policy] || p.policy);
    const i = rules.length
      ? 0
      : r.effective === "未知"
        ? 1
        : r.status === "待复核"
          ? 2
          : -1;
    if (i >= 0)
      result[i].push({
        r,
        reason: rules.length
          ? [...new Set(rules)].join(" · ")
          : i === 1
            ? "算法待定位"
            : "需核对证据",
      });
  }
  return result;
}
function refreshPriorities(initial = false) {
  if (!priorities.open) return;
  const buckets = queues();
  if (initial)
    category = Math.max(
      0,
      buckets.findIndex((q) => q.length),
    );
  const titles = ["策略命中", "其他未知算法", "其他待复核"];
  $("#priorityScope").textContent =
    (current.url ? label(current.url) : "当前组织最近成功版本") +
    " · 仅看业务路径，排除误报，不受清单筛选影响。命中按函数归组，优先显示能追溯到接口的函数。各分类不重复计数。";
  $("#priorityTabs").replaceChildren(
    ...titles.map((name, i) => {
      const b = button(
        name + " " + buckets[i].length,
        () => {
          category = i;
          refreshPriorities();
        },
        i === category ? "" : "plain",
      );
      b.setAttribute("aria-pressed", String(i === category));
      return b;
    }),
  );
  const list = $("#priorityList");
  const grouped = new Map();
  for (const item of buckets[category]) {
    const r = item.r;
    const key =
      r.function?.offset != null
        ? JSON.stringify([r.run, r.path, r.function.offset])
        : "hit-" + r.id;
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(item);
  }
  const entries = [...grouped.values()].sort(
    (a, b) =>
      Number(!!b[0].r.routes?.length) - Number(!!a[0].r.routes?.length) ||
      b.length - a.length,
  );
  list.replaceChildren();
  list.scrollTop = 0;
  if (!entries.length)
    list.append(
      el(
        "p",
        rows.length
          ? "该分类没有待处理的业务源码记录。可回到资产清单检查依赖目录和测试路径。"
          : "当前没有可分析的记录。请确认扫描已完成，并检查语言与规则覆盖范围。",
        "hint",
      ),
    );
  let n = 0;
  function more() {
    for (const group of entries.slice(n, n + 30)) {
      const { r } = group[0];
      const block = el("details", null, "priorityGroup");
      const heading = el("summary");
      const file = label(r.url || current.url) + " · " + r.path;
      heading.append(
        el("b", r.function?.name || r.symbol),
        el("span", group.length + " 条"),
        el("small", file),
      );
      if (r.routes?.length)
        heading.append(
          el("small", "入口 · " + r.routes.map((v) => v.route).join(" / ")),
        );
      block.append(heading);
      const expand = () => {
        if (!block.open || block.childElementCount > 1) return;
        for (const { r: hit, reason } of group) {
          const b = button(
            "",
            (e) => busy(e.currentTarget, () => review(hit)),
            "priorityItem",
          );
          const detail = el("div");
          detail.append(
            el("b", hit.effective + " · " + hit.symbol),
            el("small", "第 " + hit.line + " 行 · " + hit.status),
          );
          b.append(detail, el("span", reason), el("small", "查看源码 ›"));
          block.append(b);
        }
      };
      block.ontoggle = expand;
      block.open = !list.childElementCount;
      expand();
      list.append(block);
    }
    n += 30;
    if (n < entries.length)
      list.append(
        button(
          "显示更多",
          (e) => {
            e.currentTarget.remove();
            more();
          },
          "quiet",
        ),
      );
  }
  more();
}
$("#prioritize").onclick = () => {
  priorities.showModal();
  refreshPriorities(true);
};
