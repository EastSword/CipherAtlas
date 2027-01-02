"use strict";
const $ = (s) => document.querySelector(s),
  el = (name, text, cls) => {
    const n = document.createElement(name);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
let runs = [],
  current,
  rows = [],
  page = 0,
  selected,
  loading = 0;
const isTest = (r) =>
  /(^|\/)(tests?|testdata|fixtures?|__tests__)(\/|$)|(^|\/)test_|(_test|\.test)\./i.test(
    r.path,
  );
async function api(path, body) {
  const response = await fetch(
    "/api/" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const value = await response.json();
  if (response.status === 401) location.reload();
  if (!response.ok) throw Error(value.error || "读取失败");
  return value;
}
function options(node, values) {
  node.replaceChildren(
    ...values.map(([label, value]) => new Option(label, value)),
  );
}
function label(url) {
  return new URL(url).pathname.slice(1);
}
let orgId = 0,
  groups = [],
  session;
const groupOptions = () =>
  groups.map((g) => [g.name + "  (" + g.projects + ")", g.id]);
async function load(id, keep = false, requested = orgId) {
  const epoch = ++loading,
    [list, orgs] = await Promise.all([api("runs"), api("orgs")]);
  if (epoch !== loading) return;
  const run = list.find((r) => r.id === id);
  const gid =
    run?.org ?? (orgs.some((g) => g.id === requested) ? requested : 0);
  const data = await api(run ? "run/" + run.id : "org/" + gid);
  if (epoch !== loading) return;
  runs = list;
  groups = orgs;
  orgId = gid;
  options($("#group"), groupOptions());
  $("#group").value = gid;
  artifactView.sync(run, keep);
  current = run || { id: null, org: gid, state: "完成", ...data };
  rows = run ? data : data.rows;
  window.history.replaceState(null, "", run ? "#run-" + id : "#org-" + gid);
  $("#empty").hidden = true;
  $("#view").hidden = false;
  $("#summary").classList.toggle("here", !run);
  for (const selector of [
    "#manageProject",
    "#timer",
    "#again",
    ".tabs",
    ".meta",
  ])
    $(selector).hidden = !run;
  $("#renameGroup").hidden = !!run || !gid;
  $("#groupNote").hidden = !!run;
  // Runs arrive newest first. Show a running branch ahead of a newer queued one.
  const projects = new Map();
  for (const r of runs) {
    if (r.org === gid && (!projects.has(r.url) || isScanning(r)))
      projects.set(r.url, r);
  }
  $("#repoCount").textContent = "项目　" + projects.size;
  $("nav").replaceChildren();
  for (const [url, latest] of projects) {
    const btn = el("button", label(url), current.url === url ? "active" : "");
    btn.append(
      el(
        "small",
        new URL(url).host +
          " · " +
          (latest.state === "完成" ? latest.total + " 条" : latest.state),
      ),
    );
    const scanning = isScanning(latest);
    btn.title = url + " · " + latest.state;
    btn.classList.toggle("scanning", scanning);
    btn.prepend(glyph(scanning ? "scan" : "repo"));
    btn.onclick = () => load(latest.id);
    $("nav").append(btn);
  }
  if (run) {
    $("#project").textContent = label(run.url);
    options(
      $("#version"),
      runs
        .filter((r) => r.url === run.url)
        .map((r) => [
          (r.sha || "等待提交").slice(0, 10) +
            " · " +
            (r.ref || "默认分支") +
            " · " +
            r.created +
            " UTC · " +
            r.origin,
          r.id,
        ]),
    );
    $("#version").value = run.id;
    $("#version").title = run.sha || "";
    $("#state").textContent =
      run.state +
      "　" +
      run.files +
      " 个源文件 · 跳过 " +
      run.skipped +
      " · 规则 v" +
      run.policy;
  } else {
    diffRequest++;
    $("#diff").hidden = true;
    $("#inventory").hidden = false;
    $("#overview").classList.add("chosen");
    $("#changes").classList.remove("chosen");
    $("#project").textContent = "组织总览";
    $("#project").append(el("span", data.group.name, "orgName"));
    groupProgress(data.versions, projects, keep);
  }
  if (!keep) {
    resetDrill();
    expanded = false;
    $("#scope").selectedIndex = 0;
    $("#status").selectedIndex = 0;
    page = 0;
  }
  const old = $("#alg").value;
  const algs = [...new Set(rows.map((r) => r.effective))].sort();
  options($("#alg"), [["全部算法", ""], ...algs.map((a) => [a, a])]);
  if (keep && algs.includes(old)) $("#alg").value = old;
  render();
  if (run) updateDiff(keep);
  onboarding.draw();
}

function isScanning(r) {
  return r.state === "扫描中" || r.state === "下载中";
}

// Keep coverage (last successful run) separate from the live state of each project.
function groupProgress(versions, projects, keep) {
  const panel = $("#scanProgress"),
    list = $("#scanList");
  if (!keep) panel.open = false;
  const covered = versions.filter((v) => v.run).length;
  $("#coverage").textContent = versions.length
    ? `已覆盖 ${covered} / ${versions.length} 个项目，按各仓库最近一次成功扫描汇总。`
    : "当前组织还没有项目。可批量导入仓库，或在其他组织的「管理项目」里转移项目。";

  const groups = { live: [], issue: [], waiting: [], done: [] };
  for (const v of versions) {
    const r = projects.get(v.url);
    if (!r) continue;
    const kind =
      isScanning(r) && r.id !== v.run
        ? "live"
        : v.run === v.latest
          ? "done"
          : pending(r)
            ? "waiting"
            : "issue";
    groups[kind].push({ r, baseline: v.run, kind });
  }
  const { live, issue, waiting, done } = groups;
  const inProgress = live.length + waiting.length;
  const finished = !inProgress && !issue.length;
  panel.hidden = finished && !panel.open;
  if (panel.hidden) {
    list.replaceChildren();
    panel.ontoggle = null;
    return;
  }
  const currentRun = live[0]?.r;
  const mode = inProgress ? "live" : issue.length ? "issue" : "done";
  panel.dataset.mode = mode;
  const title = $("#scanNow");
  const text =
    currentRun?.state ||
    (inProgress ? "等待扫描" : issue.length ? "扫描需关注" : "扫描完成");
  const name = currentRun ? label(currentRun.url) : "";
  const key = text + (currentRun?.id ?? "");
  if (title.dataset.label !== key) {
    title.dataset.label = key;
    title.replaceChildren(
      glyph(mode === "live" ? "scan" : mode === "issue" ? "warn" : "ok"),
      el("b", text),
    );
    if (name) {
      const repo = el("span", name);
      repo.title = currentRun.url;
      title.append(repo);
    }
  }
  const totals = $("#scanTotals"),
    bar = $("#scanTrack");
  totals.replaceChildren();
  bar.hidden = !inProgress;
  bar.replaceChildren();
  for (const [kind, caption] of [
    ["done", "已完成"],
    ["live", "进行中"],
    ["waiting", "排队中"],
    ["issue", "需关注"],
  ]) {
    const count = groups[kind].length;
    if (!count && kind !== "done") continue;
    const stat = el("span", caption, kind);
    stat.append(el("b", formatCount(count)));
    totals.append(stat);
    if (count && inProgress) {
      const segment = el("i", null, kind);
      segment.style.flexGrow = count;
      bar.append(segment);
    }
  }
  // Mask one slot per project only while the slots are large enough to distinguish.
  bar.style.setProperty("--slots", versions.length <= 40 ? versions.length : 1);
  function showList() {
    const scroll = list.scrollTop;
    const focused = list.contains(document.activeElement)
      ? document.activeElement.href
      : null;
    const entries = [
      ...live,
      ...issue,
      ...waiting.sort((a, b) => a.r.id - b.r.id),
      ...done,
    ];
    const nodes = entries.map(({ r, kind, baseline }) => {
      const link = el("a", null, kind);
      link.href = "#run-" + r.id;
      link.title = r.url + " · " + (r.ref || "默认分支");
      const state = kind === "issue" ? "需关注" : r.state;
      const note =
        baseline === r.id
          ? "已计入"
          : baseline
            ? "沿用 #" + baseline
            : "未计入";
      link.append(el("span", state), el("b", label(r.url)), el("small", note));
      if (kind === "issue") link.append(el("small", r.state, "reason"));
      return link;
    });
    list.replaceChildren(...nodes);
    list.scrollTop = scroll;
    if (focused)
      (
        nodes.find((n) => n.href === focused) || panel.querySelector("summary")
      ).focus({ preventScroll: true });
  }
  panel.ontoggle = () => {
    if (panel.open) showList();
    else if (finished) panel.hidden = true;
  };
  if (panel.open) showList();
  else list.replaceChildren();
}

function render() {
  const scope = $("#scope").selectedIndex,
    status = $("#status"),
    q = $("#q").value.toLowerCase();
  const scoped = rows.filter((r) => inScope(r, scope));
  const valid = scoped.filter((r) => r.status !== "误报"),
    dist = new Map();
  for (const r of valid)
    dist.set(r.effective, (dist.get(r.effective) || 0) + 1);
  const metrics = [
    ["命中记录", valid.length],
    ["算法 / 模式", dist.size - Number(dist.has("未知"))],
    ["算法未知", dist.get("未知") || 0],
    ["待复核", valid.filter((r) => r.status === "待复核").length],
  ];
  if (!current.url)
    metrics.splice(1, 0, ["涉及项目", new Set(valid.map((r) => r.url)).size]);
  $("#metrics").classList.toggle("five", !current.url);
  $("#metrics").replaceChildren(
    ...metrics.map(([name, num]) => clickableMetric(name, num, valid)),
  );
  plot(valid, dist);
  showSignals(valid);
  const filtered = scoped.filter(
    (r) =>
      matchesDrill(r) &&
      (!rankFilter || dimension(r) === rankFilter) &&
      (!status.selectedIndex || r.status === status.value) &&
      (!$("#alg").value || r.effective === $("#alg").value) &&
      searchMatch(r, q),
  );
  $("#resultCount").textContent = formatCount(filtered.length);
  const pages = Math.max(1, Math.ceil(filtered.length / 25));
  page = Math.max(0, Math.min(page, pages - 1));
  $("#count").textContent =
    filtered.length + " 条记录 · 第 " + (page + 1) + " / " + pages + " 页";
  $("#pageNo").max = pages;
  if (document.activeElement !== $("#pageNo")) $("#pageNo").value = page + 1;
  $("#jumpPage").hidden = pages <= 1;
  $("#prev").disabled = !page;
  $("#next").disabled = page + 1 >= pages;
  $("#inventory tbody").replaceChildren();
  if (!filtered.length) {
    const tr = el("tr"),
      td = el("td", "没有符合条件的记录", "noResults");
    td.colSpan = 4;
    tr.append(td);
    $("#inventory tbody").append(tr);
  }
  for (const r of filtered.slice(page * 25, page * 25 + 25)) {
    const tr = el("tr"),
      a = el("td", r.effective),
      s = el("td"),
      p = el("td"),
      e = el("td");
    if (r.engine_alg && r.engine_alg !== r.alg)
      a.append(el("small", "引擎 " + r.engine_alg));
    if (r.effective !== r.alg) a.append(el("small", "原判 " + r.alg));
    s.append(
      el("code", r.symbol),
      el(
        "small",
        [r.module || r.lib, r.usage, r.op !== "—" ? r.op : ""]
          .filter(Boolean)
          .join(" · "),
      ),
    );
    if (r.function)
      p.append(
        button(r.function.name + "()", () => openTree(r), "jump fnJump"),
      );
    if (isVendor(r)) a.append(el("small", "依赖目录"));
    const link = el("a", r.path + ":" + r.line + ":" + r.col);
    const repo = r.url || current.url;
    if (r.url)
      p.append(
        button(
          label(r.url) + " · " + r.sha.slice(0, 8),
          () => load(r.run),
          "jump",
        ),
      );
    link.href =
      repo +
      (new URL(repo).host === "github.com" ? "/blob/" : "/-/blob/") +
      (r.sha || current.sha) +
      "/" +
      r.path.split("/").map(encodeURIComponent).join("/") +
      "#L" +
      r.line;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    p.append(link);
    if (isTest(r)) p.append(el("small", "测试路径"));
    const b = el(
      "button",
      r.status,
      r.status === "待复核" ? "tag pending" : "tag",
    );
    b.onclick = () => review(r);
    b.title =
      r.note ||
      (r.status === "自动确认"
        ? "仅确认源码规则匹配，不代表制品包含或运行使用"
        : "人工复核");
    e.append(b);
    b.classList.toggle("auto", r.status === "自动确认");
    const why = el(
      "small",
      r.confidence
        ? (r.effective !== r.alg ? "原判" : "") + r.confidence + "置信"
        : "待分析",
    );
    why.title = r.reason || "历史记录待分析";
    e.append(why);
    tr.append(a, s, p, e);
    $("#inventory tbody").append(tr);
  }
}
async function review(r) {
  const history = await api("history/" + r.id);
  selected = r;
  $("#issueHit").disabled = r.status === "误报";
  const source = await api("source/" + r.id).catch(() => []);
  $("#source").replaceChildren(
    ...source.map(([n, s]) =>
      el("div", n + "  " + s, n === r.line ? "focus" : ""),
    ),
  );
  $("#original").textContent =
    (r.url ? label(r.url) + " · " : "") +
    r.path +
    ":" +
    r.line +
    " · " +
    r.symbol +
    " · 原始判断 " +
    r.alg;
  showProof(r);
  const f = $("#edit").elements;
  f.alg.value = r.effective;
  f.status.value = r.rev ? r.status : "已确认";
  f.note.value = "";
  $("#history").replaceChildren(
    ...history.map((x) =>
      el("p", x.created + " UTC · " + x.status + " · " + x.alg + "　" + x.note),
    ),
  );
  $("#review").showModal();
}
$("#edit").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("edit", {
      id: selected.id,
      rev: selected.rev,
      ...Object.fromEntries(new FormData(e.target)),
    });
    $("#review").close();
    if ($("#treeDialog").open) $("#treeDialog").close();
    await load(current.id, true);
    $("#gov").dispatchEvent(new Event("reviewed"));
    refreshPriorities();
  } catch (err) {
    alert(err.message);
  }
};
for (const b of document.querySelectorAll(".cancel"))
  b.onclick = () => b.closest("dialog").close();
for (const s of ["#q", "#alg", "#scope", "#status", "#usage", "#confidence"])
  $(s).oninput = () => {
    if ($("#status").value === "误报") drillType = policyFilter = "";
    page = 0;
    render();
  };
$("#version").onchange = (e) => load(Number(e.target.value));
$("#prev").onclick = () => goPage(page - 1);
$("#next").onclick = () => goPage(page + 1);
$("#download").onclick = async () => {
  await api("export", {
    kind: current.url ? "run" : "org",
    ids: [current.id ?? orgId],
  });
  const a = el("a");
  a.href = URL.createObjectURL(
    new Blob(
      [
        JSON.stringify(
          current.url
            ? { run: current, findings: rows }
            : {
                organization: current.group,
                versions: current.versions,
                findings: rows,
              },
          null,
          2,
        ),
      ],
      {
        type: "application/json",
      },
    ),
  );
  a.download =
    "CipherAtlas-inventory-" +
    (current.sha || current.id || "org-" + orgId) +
    ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};

// All graphics use local SVG paths and the current palette.
const paths = {
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M9 9a3 3 0 1 1 4.5 2.6Q12 12.4 12 14m0 3v.1",
  flag: "M5 21V4q4-2 7 0t7 0v10q-4 2-7 0t-7 0",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  org: "M3 21V5l11-2v18M14 9h7v12M1 21h22M7 8h3m-3 4h3m-3 4h3m7-3h1m-1 4h1",
  repo: "M5 17V5a2 2 0 0 1 2-2h12v14H7a2 2 0 0 0 0 4h12M17 17v4M9 7h5",
  layers: "m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  audit: "M14 3H5v18h14v-13zM14 3v6h5M8 12h5m-5 4h8",
  link: "m9 15 6-6M8 10 5 13a4.25 4.25 0 0 0 6 6l3-3M16 14l3-3a4.25 4.25 0 0 0-6-6l-3 3",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  down: "m6 9 6 6 6-6",
  sun: "M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M20 4l-1.5 1.5m-13 13L4 20",
  moon: "M21 14A9.5 9.5 0 0 1 10 3 9.25 9.25 0 1 0 21 14Z",
  add: "M12 5v14M5 12h14",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6",
  export: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  scan: "M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M2 12h20",
  key: "M13 12a5.5 5.5 0 1 0-2-2L3 18v3h4v-3h3v-3zM16 7h.01",
  warn: "M12 3 2 21h20zM12 10v4m0 3v.1",
  edit: "M14 5 4 15l-1 5 5-1 10-10zM15 4l2-2 4 4-2 2",
  reset: "M4 10a8 8 0 1 1 1 7M4 4v6h6",
  remove: "M5 12h14",
  ok: "m4 12 5 5L20 6",
  stack: "M3 9h7l2 2h9v9H3ZM3 9V5h8l2 2h8v4",
};
function vector(tag, attributes) {
  const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attributes)) n.setAttribute(k, v);
  return n;
}
function glyph(name) {
  const n = vector("svg", {
    viewBox: "0 0 24 24",
    "aria-hidden": "true",
    class: "glyph",
    fill: "none",
    stroke: "currentColor",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "stroke-width": 1.75,
  });
  n.append(vector("path", { d: paths[name] }));
  return n;
}
function initAppearance() {
  const setTheme = (light) => {
    document.documentElement.classList.toggle("light", light);
    for (const b of document.querySelectorAll(".theme")) {
      b.replaceChildren(glyph(light ? "moon" : "sun"));
      b.title = light ? "使用深色" : "使用浅色";
      b.setAttribute("aria-label", b.title);
      b.onclick = () => {
        setTheme(!light);
        try {
          localStorage.setItem("atlas.theme", light ? "dark" : "light");
        } catch {}
      };
    }
  };
  let light = false;
  try {
    light = localStorage.getItem("atlas.theme") === "light";
  } catch {}
  setTheme(light);
  for (const [id, icon] of Object.entries({
    summary: "grid",
    handbook: "help",
    prioritize: "flag",
    capabilities: "layers",
    logs: "audit",
    accounts: "link",
    plans: "clock",
    add: "add",
    download: "export",
    exportDiff: "export",
    timer: "clock",
    again: "reset",
    renameGroup: "edit",
  }))
    $("#" + id).prepend(glyph(icon));
  $(".scanExpand").append(glyph("down"));
  $(".groupSelect").prepend(glyph("org"));
  $(".searchBox").prepend(glyph("search"));
  $("#allAlgs").onclick = () => {
    expanded = !expanded;
    render();
  };
}

const formatCount = (n) => n.toLocaleString("zh-CN");
function metric(name, n) {
  const kinds = {
    命中记录: "scan",
    涉及项目: "stack",
    "算法 / 模式": "key",
    算法未知: "warn",
    待复核: "clock",
    新增记录: "add",
    减少记录: "remove",
    匹配记录: "ok",
    变化文件: "audit",
  };
  const tile = el("div", null, kinds[name]);
  tile.append(el("small", name), el("b", formatCount(n)), glyph(kinds[name]));
  return tile;
}
let expanded = false,
  rankFilter = "";
const dimension = (r) => (current.url ? r.lib : r.url);
function plot(valid, dist) {
  const whole = valid.length;
  const sorted = [...dist].sort((a, b) => b[1] - a[1]);
  const root = $("#charts"),
    ranks = $("#ranks"),
    toggle = $("#allAlgs");
  const previousOffset = expanded
    ? root.querySelector(".legend")?.scrollTop
    : 0;
  root.replaceChildren();
  ranks.replaceChildren();
  toggle.hidden = sorted.length <= 6;
  toggle.textContent = expanded ? "收起" : "查看全部";
  toggle.setAttribute("aria-expanded", String(expanded));
  $("#breakdown").textContent = current.url ? "密码库排行" : "项目命中排行";
  const grouped = new Map();
  for (const r of valid)
    grouped.set(dimension(r), (grouped.get(dimension(r)) || 0) + 1);
  if (!grouped.has(rankFilter)) rankFilter = "";
  if (!whole) {
    root.append(
      el(
        "p",
        current.state === "完成" ? "当前范围暂无有效命中" : current.state,
        "noResults",
      ),
    );
    ranks.append(el("p", "暂无可排名的命中记录", "noResults"));
    return;
  }
  const d = el("div", null, "ring");
  const svg = vector("svg", { viewBox: "0 0 120 120", "aria-hidden": "true" });
  d.append(svg, el("b", formatCount(whole)), el("small", "有效命中"));
  const list = el("div", null, "legend");
  const visible =
    sorted.length > 6 && !expanded
      ? [
          ...sorted.slice(0, 5),
          [null, sorted.slice(5).reduce((s, item) => s + item[1], 0)],
        ]
      : sorted;
  let offset = 0;
  visible.forEach(([name, n], i) => {
    const share = (n / whole) * 100;
    const color = name === null ? "rest" : "tone" + (i % 6);
    const gap = visible.length === 1 ? 0 : Math.min(0.85, share * 0.3);
    const arc = vector("circle", {
      cx: 60,
      cy: 60,
      r: 51,
      "stroke-width": 11,
      fill: "none",
      class: color,
      pathLength: 100,
      "stroke-dasharray": share - gap + " 100",
      "stroke-dashoffset": -(offset + gap / 2),
    });
    svg.append(arc);
    offset += share;
    const item = el("button", null, color);
    const selected = !!name && $("#alg").value === name;
    item.setAttribute("aria-pressed", String(selected));
    item.title = name ?? "展开全部算法";
    const title = vector("title", {});
    title.textContent = (name ?? "其他") + " · " + formatCount(n) + " 条";
    arc.append(title);
    item.append(
      el("i"),
      el("span", name ?? "其他"),
      el("em", formatCount(n)),
      el("small", (share < 0.05 ? "<0.1" : share.toFixed(1)) + "%"),
    );
    item.onclick = () => {
      if (name === null) {
        expanded = true;
        render();
        return;
      }
      if (selected) {
        $("#alg").value = "";
        page = 0;
        render();
      } else drill("算法", name);
    };
    arc.onclick = item.onclick;
    arc.onmouseenter = () => item.classList.add("lit");
    arc.onmouseleave = () => item.classList.remove("lit");
    item.onmouseenter = () => arc.classList.add("lit");
    item.onmouseleave = () => arc.classList.remove("lit");
    list.append(item);
  });
  root.append(d, list);
  list.scrollTop = previousOffset || 0;
  const groups = [...grouped].sort((a, b) => b[1] - a[1]);
  for (const [name, n] of groups) {
    const active = rankFilter === name;
    const row = el("button");
    const bar = el("progress");
    bar.max = groups[0][1];
    bar.value = n;
    row.title = name;
    row.setAttribute("aria-pressed", String(active));
    row.append(
      el("span", current.url ? name : label(name)),
      bar,
      el("em", formatCount(n)),
    );
    row.onclick = () => {
      const pos = ranks.scrollTop;
      if (active) {
        rankFilter = "";
        page = 0;
        render();
      } else drill("排行", name);
      ranks.scrollTop = pos;
    };
    ranks.append(row);
  }
  if (rankFilter) {
    const clear = el("button", "清除筛选", "quiet");
    clear.onclick = () => {
      rankFilter = "";
      page = 0;
      render();
    };
    $("#breakdown").append(clear);
  }
}
