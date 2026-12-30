"use strict";
const periods = [
  [15, "每 15 分钟"],
  [60, "每小时"],
  [360, "每 6 小时"],
  [1440, "每天"],
  [10080, "每周"],
];
const field = (id, k) => $(id).elements.namedItem(k);
const info = () => api("settings");
const pending = (r) => ["排队中", "下载中", "扫描中"].includes(r.state);
const values = (e) => Object.fromEntries(new FormData(e.target));
function button(title, action, cls = "plain") {
  const b = el("button", title, cls);
  b.type = "button";
  b.onclick = action;
  return b;
}
async function busy(b, fn) {
  b.disabled = true;
  try {
    await fn();
  } catch (err) {
    alert(err.message);
  } finally {
    b.disabled = false;
  }
}
const endpoint = (h) => (h.startsWith("http://") ? h : "https://" + h);
function accounts(data, control, value, origin) {
  options(control, [
    ["公开仓库", ""],
    ...data.accounts
      .filter(
        (a) =>
          data.hosts.includes(a.host) &&
          (!origin || origin === endpoint(a.host)),
      )
      .map((a) => [
        a.host + " / " + a.login + (a.kind === "gh" ? " · CLI" : ""),
        a.id,
      ]),
  ]);
  if ([...control.options].some((o) => o.value === value))
    control.value = value;
}
function httpWarning(sel, enabled) {
  const row = $(sel),
    box = row.querySelector("input");
  row.hidden = !enabled;
  box.checked = false;
  box.required = enabled;
}
const siteAddress = field("#siteForm", "address");
function editSite() {
  const editing = $("#siteManager").open || !!siteAddress.value.trim();
  $("#auth").hidden = $("#saveConnection").hidden = editing;
  if (editing) {
    field("#auth", "host").value = "";
    $("#targetHost").textContent = "";
    field("#auth", "token").value = "";
    httpWarning("#tokenWarning", false);
    $("#credentials").disabled = true;
    $("#saveConnection").disabled = true;
  }
}
function resetSite() {
  $("#siteForm").reset();
  httpWarning("#siteWarning", false);
  $("#siteManager").open = false;
  editSite();
}
$("#siteManager").ontoggle = () => {
  if (!$("#siteManager").open) {
    if ($("#auth").hidden) {
      resetSite();
      field("#auth", "host").onchange?.();
    }
  } else editSite();
};
$("#cancelSite").onclick = () => {
  $("#siteManager").open = false;
};
siteAddress.oninput = () => {
  editSite();
  httpWarning("#siteWarning", /^http:\/\//i.test(siteAddress.value.trim()));
};
$("#siteForm").onsubmit = (e) => {
  e.preventDefault();
  const x = values(e);
  busy(e.submitter, async () => {
    const added = await api("site", {
      address: x.address,
      allow_http: x.allow_http === "on",
    });
    await manage(added.host);
    resetSite();
    field("#auth", "host").onchange();
    field("#auth", "token").focus();
  });
};
async function manage(selected) {
  const data = await info(),
    host = field("#auth", "host");
  options(host, [
    ["请选择托管平台", ""],
    ...data.hosts.map((h) => [
      h === "gitlab.com"
        ? "GitLab.com（官方云服务）"
        : h === "github.com"
          ? "GitHub.com"
          : endpoint(h) + (h.startsWith("http://") ? " · 明文" : ""),
      h,
    ]),
  ]);
  const custom = data.hosts.filter(
    (h) => !["github.com", "gitlab.com"].includes(h),
  );
  if (data.hosts.includes(selected)) host.value = selected;
  else if (custom.length === 1) host.value = custom[0];
  $("#sites").replaceChildren(
    ...data.sites.map((site) => {
      const row = el("div", null, "row item");
      row.append(
        el("span", endpoint(site), "grow"),
        button("移除站点", (e) =>
          busy(e.currentTarget, async () => {
            if (!confirm("移除此站点？已有的扫描历史会保留。")) return;
            await api("unsite", { host: site });
            await manage();
          }),
        ),
      );
      return row;
    }),
  );
  host.onchange = () => {
    field("#auth", "token").value = "";
    const ready =
      !!host.value && !$("#siteManager").open && !siteAddress.value.trim();
    $("#chooseHost").hidden = ready;
    $("#credentials").hidden = $("#credentials").disabled = !ready;
    $("#saveConnection").disabled = !ready;
    $("#targetHost").textContent = ready ? endpoint(host.value) : "";
    httpWarning("#tokenWarning", host.value.startsWith("http://"));
    const github = host.value === "github.com";
    $("#gh").hidden = !github || !data.gh;
    $("#scopeHelp").textContent = github
      ? "选择需要访问的仓库，授予 Contents 只读权限。"
      : host.value === "gitlab.com"
        ? "仅限 GitLab.com 签发的令牌。公司自建 GitLab 请在上方添加站点，切勿在此输入公司令牌。"
        : "需具备 read_api 和 read_repository 权限。验证成功后将令牌保存到本机系统钥匙串。";
  };
  host.onchange();
  $("#linked").replaceChildren();
  for (const a of data.accounts) {
    const row = el("div", null, "row item");
    row.append(
      el(
        "span",
        a.host + " / " + a.login + (a.kind === "gh" ? " · CLI" : " · Token"),
        "grow",
      ),
      button("移除", async (e) => {
        if (
          !confirm("移除本机连接并停止引用它的扫描计划？远端令牌不会被撤销。")
        )
          return;
        await busy(e.target, async () => {
          await api("forget", { id: a.id });
          await manage();
        });
      }),
    );
    $("#linked").append(row);
  }
  if (!$("#connect").open) $("#connect").showModal();
}
let lastConnection = "";
$("#connect").onclose = async () => {
  $("#auth").reset();
  resetSite();
  if ($("#import").open) {
    const selector = field("#new", "account");
    accounts(await info(), selector, lastConnection || selector.value);
    if (selector.value !== pickerAccount) pick();
  }
  lastConnection = "";
};
async function connect(kind, b) {
  const token = field("#auth", "token");
  const host = field("#auth", "host").value;
  const target = $("#targetHost").textContent;
  if (
    !host ||
    $("#siteManager").open ||
    siteAddress.value.trim() ||
    $("#credentials").disabled ||
    target !== endpoint(host)
  ) {
    token.value = "";
    return alert("请先完成站点添加并核对令牌接收站点");
  }
  const body = {
    host,
    target,
    kind,
    token: kind === "pat" ? token.value : "",
    allow_http: field("#auth", "allow_http").checked,
  };
  token.value = "";
  await busy(b, async () => {
    const a = await api("connect", body);
    lastConnection = a.id;
    await manage(a.host);
    if ($("#import").open) $("#connect").close();
  });
}
$("#accounts").onclick = $("#manage").onclick = manage;
$("#auth").onsubmit = (e) => {
  e.preventDefault();
  connect("pat", e.submitter);
};
$("#gh").onclick = (e) => connect("gh", e.target);
let pickerAccount = "",
  available = [],
  picked = new Set(),
  nextPage = 1,
  sequence = 0;
function visible() {
  return available.filter((r) =>
    label(r.url).toLowerCase().includes($("#filterRepos").value.toLowerCase()),
  );
}
function renderChoices() {
  $("#choices").replaceChildren();
  for (const r of visible()) {
    const l = el("label", null, "repo");
    const c = el("input");
    c.type = "checkbox";
    c.checked = picked.has(r.url);
    c.onchange = () => {
      if (c.checked) picked.add(r.url);
      else picked.delete(r.url);
      countChoices();
    };
    l.append(
      c,
      el("span", label(r.url), "grow"),
      el("small", r.private ? "非公开" : "公开"),
    );
    $("#choices").append(l);
  }
  countChoices();
}
function countChoices() {
  $("#checked").textContent =
    "已选 " + picked.size + " / 已加载 " + available.length;
}
async function moreRepos() {
  const seq = sequence;
  $("#more").disabled = true;
  try {
    const result = await api("repos", { id: pickerAccount, page: nextPage });
    if (seq !== sequence) return;
    nextPage++;
    available.push(...result.items);
    $("#more").hidden = !result.more;
    renderChoices();
  } catch (e) {
    if (seq === sequence)
      $("#checked").textContent = e.message + "。也可直接粘贴地址。";
  } finally {
    $("#more").disabled = false;
  }
}
function pick() {
  pickerAccount = field("#new", "account").value;
  sequence++;
  available = [];
  picked.clear();
  nextPage = 1;
  $("#filterRepos").value = "";
  $("#choices").replaceChildren();
  $("#picker").hidden = !pickerAccount;
  $("#temporary").hidden = !!pickerAccount;
  field("#new", "token").value = "";
  if (pickerAccount) {
    $("#checked").textContent = "正在读取仓库…";
    $("#more").hidden = false;
    moreRepos();
  }
}
$("#more").onclick = moreRepos;
$("#filterRepos").oninput = renderChoices;
$("#selectVisible").onclick = () => {
  const list = visible(),
    all = list.every((r) => picked.has(r.url));
  for (const r of list)
    if (all) picked.delete(r.url);
    else picked.add(r.url);
  renderChoices();
};
field("#new", "account").onchange = pick;
async function openImport(r) {
  const form = $("#new");
  form.reset();
  options(form.elements.org, groupOptions());
  form.elements.org.value = orgId;
  accounts(await info(), form.elements.account, r?.account);
  options(form.elements.minutes, [
    ["仅扫描一次", 0],
    ...periods.map(([v, n]) => ["立即扫描，随后" + n, v]),
  ]);
  form.elements.urls.value = r ? (r.url + " " + r.ref).trim() : "";
  $("#importGuide").hidden = !!r || session.guide?.state !== "active";
  $("#import").showModal();
  pick();
}
$("#add").onclick = () => openImport();
$("#again").onclick = () => openImport(current);
$("#import").onclose = () => {
  sequence++;
  $("#new").reset();
  available = [];
  picked.clear();
  $("#choices").replaceChildren();
};
$("#new").onsubmit = (e) => {
  e.preventDefault();
  const x = values(e),
    items = [...picked].map((url) => ({ url }));
  for (const line of x.urls.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const [url, ref = "", extra] = line.trim().split(/\s+/);
    if (extra) return alert("每行仅接受地址和可选的分支或标签");
    items.push({ url, ref });
  }
  if (!items.length) return alert("请至少选择一个仓库或填写一个地址");
  const httpItem = items.find((i) => /^http:\/\//i.test(i.url));
  const allowHttp = Boolean(httpItem && x.token.trim());
  if (
    allowHttp &&
    !confirm(
      "此临时令牌和仓库内容将通过 HTTP 明文传输。仅在可信内网使用，确认继续？",
    )
  )
    return;
  field("#new", "token").value = "";
  busy(e.submitter, async () => {
    const result = await api("batch", {
      items,
      allow_http: allowHttp,
      org: Number(x.org),
      account: x.account,
      token: x.token,
      minutes: Number(x.minutes),
    });
    $("#import").close();
    await load(result.id);
    if (items.length > 1) await showPlans();
  });
};
let planning;
async function plan(r) {
  planning = r;
  const data = await info(),
    entry = data.schedules.find((s) => s.url === r.url && s.ref === r.ref);
  $("#planRepo").textContent = label(r.url) + " · " + (r.ref || "默认分支");
  accounts(
    data,
    field("#plan", "account"),
    entry?.account ?? r.account,
    new URL(r.url).origin,
  );
  const minutes = field("#plan", "minutes");
  options(minutes, [["停用", 0], ...periods.map(([v, n]) => [n, v])]);
  minutes.value = entry?.minutes || 0;
  $("#schedule").showModal();
}
$("#timer").onclick = () => plan(current);
$("#plan").onsubmit = (e) => {
  e.preventDefault();
  const body = { ...values(e), url: planning.url, ref: planning.ref };
  busy(e.submitter, async () => {
    await api("schedule", body);
    $("#schedule").close();
    await showPlans();
  });
};
async function showPlans() {
  const data = await info();
  $("#scheduled").replaceChildren();
  if (!data.schedules.length)
    $("#scheduled").append(
      el("p", "暂无计划。打开项目，选择“定时扫描”即可设置。", "hint"),
    );
  for (const r of data.schedules) {
    const row = el("div", null, "item row"),
      box = el("div", null, "grow");
    box.append(
      el("div", label(r.url) + " · " + (r.ref || "默认分支")),
      el(
        "small",
        periods.find(([v]) => v === r.minutes)[1] +
          " · 下次 " +
          new Date(r.due * 1000).toLocaleString(),
      ),
    );
    row.append(
      box,
      button("设置", () => plan(r)),
    );
    $("#scheduled").append(row);
  }
  await refreshRecent();
  if (!$("#queue").open) $("#queue").showModal();
}
async function refreshRecent() {
  const all = await api("runs");
  $("#recent").replaceChildren();
  for (const r of all.filter((r, i) => i < 30 || pending(r))) {
    const b = button(
      "",
      async () => {
        $("#queue").close();
        await load(r.id);
      },
      "item row",
    );
    b.append(
      el("span", label(r.url) + " · " + (r.ref || "默认分支"), "grow"),
      el("small", r.origin + " · " + r.state),
    );
    $("#recent").append(b);
  }
}
$("#plans").onclick = showPlans;
const versionText = (r) =>
  (r.ref || "默认分支") + " · " + r.sha.slice(0, 9) + " · #" + r.id;
let diffRequest = 0,
  deltaData,
  versions = [];
function updateDiff(keep) {
  const before = $("#before"),
    after = $("#after");
  versions = runs.filter((r) => r.url === current.url && r.state === "完成");
  const vals = versions.map((r) => [versionText(r), r.id]);
  const a = Number(before.value),
    b = Number(after.value);
  options(before, vals);
  options(after, vals);
  const target =
    versions.find((r) => r.id === (keep ? b : current.id)) || versions[0];
  const base =
    (keep && versions.find((r) => r.id === a)) ||
    versions.find((r) => r.id < target?.id) ||
    versions.find((r) => r !== target);
  if (target) after.value = target.id;
  if (base) before.value = base.id;
  if (!$("#diff").hidden) loadDiff();
}
function tab(diff) {
  $("#diff").hidden = !diff;
  $("#inventory").hidden = diff;
  $("#changes").classList.toggle("chosen", diff);
  $("#overview").classList.toggle("chosen", !diff);
  if (diff) loadDiff();
  else {
    diffRequest++;
    window.history.replaceState(null, "", "#run-" + current.id);
  }
}
$("#changes").onclick = () => tab(true);
$("#overview").onclick = () => tab(false);
$("#swap").onclick = () => {
  const v = $("#before").value;
  $("#before").value = $("#after").value;
  $("#after").value = v;
  loadDiff();
};
$("#before").onchange = $("#after").onchange = loadDiff;
async function loadDiff() {
  const seq = ++diffRequest,
    a = $("#before").value,
    b = $("#after").value,
    intro = $("#diffIntro");
  $("#diffBody").hidden = true;
  if (versions.length < 2) {
    intro.textContent =
      "请再扫描同一仓库的另一个分支或标签，至少需要两次成功扫描。";
    return;
  }
  if (a === b) {
    intro.textContent = "请选两个不同的扫描批次。";
    return;
  }
  intro.textContent = "比较原始结果…";
  try {
    const d = await api("diff/" + a + "/" + b);
    if (seq !== diffRequest) return;
    window.history.replaceState(null, "", "#diff-" + a + "-" + b);
    deltaData = {
      ...d,
      base: versions.find((r) => r.id === +a),
      target: versions.find((r) => r.id === +b),
    };
    intro.textContent = ["按扫描原判比较，不含人工修订。", ...d.warnings].join(
      " ",
    );
    $("#dmetrics").replaceChildren(
      ...[
        ["新增记录", d.added.length],
        ["减少记录", d.removed.length],
        ["匹配记录", d.same],
        [
          "变化文件",
          new Set([...d.added, ...d.removed].map((r) => r.path)).size,
        ],
      ].map(([name, n]) => metric(name, n)),
    );
    const changed = d.totals.filter((r) => r.before !== r.after);
    $("#dsummary").replaceChildren(
      ...changed.map((r) =>
        button(r.alg + "　" + r.before + " → " + r.after, () => {
          $("#deltaAlg").value = r.alg;
          showDelta();
        }),
      ),
    );
    if (!changed.length) $("#dsummary").textContent = "各算法的命中总量相同。";
    options($("#deltaAlg"), [
      ["全部算法", ""],
      ...[...new Set([...d.added, ...d.removed].map((r) => r.alg))].map((a) => [
        a,
        a,
      ]),
    ]);
    $("#deltaType").selectedIndex = 0;
    $("#deltaPath").value = "";
    $("#diffBody").hidden = false;
    showDelta();
  } catch (e) {
    intro.textContent = e.message;
  }
}
function showDelta() {
  const d = deltaData;
  $("#delta").replaceChildren();
  for (const [label, version, items] of [
    ["新增", d.target, d.added],
    ["减少", d.base, d.removed],
  ]) {
    if ($("#deltaType").selectedIndex && $("#deltaType").value !== label)
      continue;
    for (const r of items) {
      if ($("#deltaAlg").value && r.alg !== $("#deltaAlg").value) continue;
      if (
        ![r.path, r.symbol, r.lib]
          .join(" ")
          .toLowerCase()
          .includes($("#deltaPath").value.toLowerCase().trim())
      )
        continue;
      const tr = el("tr"),
        loc = el("td"),
        a = el("a", r.path + ":" + r.line);
      a.href =
        version.url +
        (new URL(version.url).host === "github.com" ? "/blob/" : "/-/blob/") +
        version.sha +
        "/" +
        r.path.split("/").map(encodeURIComponent).join("/") +
        "#L" +
        r.line;
      a.target = "_blank";
      a.rel = "noreferrer";
      loc.append(a);
      tr.append(
        el("td", label, label === "新增" ? "plus" : "minus"),
        el("td", r.alg),
        el("td", r.lib + " · " + r.symbol),
        loc,
      );
      $("#delta").append(tr);
    }
  }
  if (!$("#delta").children.length) {
    const tr = el("tr"),
      td = el("td", "没有符合条件的增减记录");
    td.colSpan = 4;
    tr.append(td);
    $("#delta").append(tr);
  }
}
$("#deltaPath").oninput = showDelta;
$("#deltaType").onchange = $("#deltaAlg").onchange = showDelta;
$("#exportDiff").onclick = async () => {
  await api("export", {
    kind: "diff",
    ids: [deltaData.base.id, deltaData.target.id],
  });
  const a = el("a");
  a.download =
    "CipherAtlas-diff-" +
    deltaData.base.id +
    "-" +
    deltaData.target.id +
    ".json";
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(deltaData, null, 2)], {
      type: "application/json",
    }),
  );
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};
async function route() {
  const hash = location.hash;
  const pair = hash.match(/^#diff-(\d+)-(\d+)$/);
  if (!$("#diff").hidden) tab(false);
  const org = hash.match(/^#org-(\d+)$/);
  await load(
    pair ? Number(pair[2]) : org ? null : Number(hash.slice(5)),
    false,
    org ? Number(org[1]) : 0,
  );
  if (
    pair &&
    current?.url &&
    versions.some((v) => v.id === Number(pair[1])) &&
    versions.some((v) => v.id === Number(pair[2]))
  ) {
    $("#before").value = pair[1];
    $("#after").value = pair[2];
    tab(true);
  }
}

window.addEventListener("hashchange", () => {
  if (session?.name) route();
});
setInterval(async () => {
  if (!session?.name) return;
  const who = await api("session");
  if (who.name !== session.name) {
    location.reload();
    return;
  }
  onboarding.sync(who.guide);
  if ($("#queue").open) return refreshRecent();
  if ($("dialog[open]")) return;
  if (runs.some(pending)) return load(current?.id, true);
  const latest = await api("runs");
  if (
    latest.length !== runs.length ||
    latest.some((r, i) => r.id !== runs[i]?.id || r.org !== runs[i]?.org)
  )
    await load(current?.id, true);
}, 4500);
