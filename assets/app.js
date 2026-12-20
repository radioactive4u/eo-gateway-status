const STATUS_LABEL = {
  operational: "Operational",
  degraded: "Degraded",
  regional: "Regional",
  down: "Down",
  unknown: "Unknown",
};

const CLASS_LABEL = {
  ok: "ok",
  auth_redirect: "auth redirect",
  rate_limited: "rate limited",
  gateway_error: "gateway error",
  timeout: "timeout",
  tls_error: "TLS error",
  connection_error: "connection error",
  unexpected_status: "unexpected status",
};

const HEADLINE = {
  operational: "All monitored gateways are responding",
  degraded: "A check failed once and is not a confirmed outage",
  regional: "A gateway is failing from only one vantage",
  down: "A gateway is failing from every active vantage",
  unknown: "Waiting for a fresh check",
};

const FRESHNESS_LABEL = {
  fresh: "Fresh",
  delayed: "Delayed",
  stale: "Stale",
  error: "Error",
  unknown: "Unknown",
};

const banner = document.querySelector("#banner");
const bannerKicker = document.querySelector("#banner-kicker");
const bannerTitle = document.querySelector("#banner-title");
const bannerDetail = document.querySelector("#banner-detail");
const bannerMeta = document.querySelector("#banner-meta");
const groupsRoot = document.querySelector("#gateway-groups");
const freshnessRoot = document.querySelector("#freshness-table");
const freshnessSection = document.querySelector("#freshness");
const gatewaysTitle = document.querySelector("#gateways-title");
const incidentList = document.querySelector("#incident-list");
const domainPanel = document.querySelector("#domain-panel");
const skipLink = document.querySelector(".skip");

const TAB_IDS = ["eo", "bathymetry"];
const TAB_LABEL = {
  eo: "Earth Observation",
  bathymetry: "Bathymetry",
};

let currentStatus = null;
let activeTab = "eo";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function formatUtc(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const formatted = new Intl.DateTimeFormat("en-GB", {
    timeZone: "UTC",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(date);
  return `${formatted} UTC`;
}

function formatLocal(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function ageLabel(iso) {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const minutes = Math.max(0, Math.round((Date.now() - then) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} hr ago`;
  return `${Math.round(hours / 24)} days ago`;
}

function clockStale(iso, staleAfterMinutes) {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return true;
  return Date.now() - then > staleAfterMinutes * 60 * 1000;
}

function uptimeLabel(view, limit) {
  if (view.uptime_percent == null || !view.checks_in_window) return "no samples yet";
  const percent = `${view.uptime_percent}%`;
  if (view.checks_in_window >= limit) return `${percent} of the last 7 days`;
  const noun = view.checks_in_window === 1 ? "check" : "checks";
  return `${percent} of ${view.checks_in_window} ${noun}`;
}

function badge(status) {
  const node = el("span", `badge ${status || "unknown"}`, STATUS_LABEL[status] || FRESHNESS_LABEL[status] || status || "Unknown");
  return node;
}

function freshnessBadge(status) {
  return el("span", `badge ${status || "unknown"}`, FRESHNESS_LABEL[status] || status || "Unknown");
}

function formatAgeHours(age) {
  if (age == null || Number.isNaN(Number(age))) return "—";
  const hours = Number(age);
  if (hours < 72) return `${hours.toFixed(1)}h ago`;
  return `${(hours / 24).toFixed(1)}d ago`;
}

function countLine(overall) {
  return ["operational", "degraded", "regional", "down", "unknown"]
    .filter((key) => overall[key])
    .map((key) => `${overall[key]} ${key}`)
    .join(" · ");
}

function gatewayDomain(gateway) {
  const domain = String((gateway && gateway.domain) || "eo").trim().toLowerCase();
  return domain || "eo";
}

function tabFromHash(hash) {
  const value = String(hash || "").replace(/^#/, "").trim().toLowerCase();
  return TAB_IDS.includes(value) ? value : "eo";
}

function gatewaysForTab(status, tab) {
  return (status.gateways || []).filter((gateway) => gatewayDomain(gateway) === tab);
}

function summarizeStatuses(statuses) {
  const counts = { operational: 0, degraded: 0, regional: 0, down: 0, unknown: 0 };
  statuses.forEach((status) => {
    counts[counts[status] == null ? "unknown" : status] += 1;
  });
  let headline = "operational";
  if (counts.down) headline = "down";
  else if (counts.regional) headline = "regional";
  else if (counts.degraded) headline = "degraded";
  else if (counts.unknown) headline = "unknown";
  else if (!statuses.length) headline = "unknown";
  return { status: headline, ...counts };
}

function domainSummary(status, tab) {
  const published = (status.overall_by_domain || {})[tab];
  if (published && published.status) return published;
  return summarizeStatuses(gatewaysForTab(status, tab).map((gateway) => gateway.status || "unknown"));
}

function tabCountLabel(summary) {
  const total = ["operational", "degraded", "regional", "down", "unknown"]
    .reduce((sum, key) => sum + (summary[key] || 0), 0);
  if (!total) return "–";
  if (summary.down) return `${summary.down} down`;
  if (summary.regional) return `${summary.regional} regional`;
  if (summary.degraded) return `${summary.degraded} degraded`;
  if (summary.unknown) return `${summary.unknown} unknown`;
  return `${summary.operational || 0}/${total}`;
}

function renderTabs(status) {
  TAB_IDS.forEach((tab) => {
    const summary = domainSummary(status, tab);
    const selected = tab === activeTab;
    const link = document.querySelector(`#tab-${tab}`);
    const dot = document.querySelector(`[data-tab-dot="${tab}"]`);
    const count = document.querySelector(`[data-tab-count="${tab}"]`);
    if (link) link.setAttribute("aria-selected", selected ? "true" : "false");
    if (dot) dot.className = `tab-dot ${summary.status || "unknown"}`;
    if (count) count.textContent = tabCountLabel(summary);
    if (link) {
      const issues = (summary.down || 0) + (summary.degraded || 0) + (summary.regional || 0);
      link.setAttribute(
        "aria-label",
        issues
          ? `${TAB_LABEL[tab]}, ${STATUS_LABEL[summary.status] || summary.status}, ${tabCountLabel(summary)}`
          : `${TAB_LABEL[tab]}, ${STATUS_LABEL[summary.status] || summary.status}`,
      );
    }
  });
  if (domainPanel) domainPanel.setAttribute("aria-labelledby", `tab-${activeTab}`);
}

function renderBanner(status) {
  const overall = domainSummary(status, activeTab);
  const headline = overall.status || "unknown";
  banner.className = `banner banner-${headline}`;
  if (bannerKicker) bannerKicker.textContent = TAB_LABEL[activeTab] || "Ecosystem";
  bannerTitle.textContent = HEADLINE[headline] || HEADLINE.unknown;
  const counts = countLine(overall);
  const labels = Object.values(status.vantages || {})
    .map((vantage) => vantage.label || vantage.id)
    .filter(Boolean);
  const vantageText = labels.length ? `Vantages: ${labels.join(", ")}` : "No vantages have reported yet";
  bannerDetail.textContent = [counts, vantageText].filter(Boolean).join(" · ");
  const updated = status.generated_at;
  bannerMeta.textContent = updated
    ? `Updated ${formatUtc(updated)} · ${formatLocal(updated)} your time`
    : "";
}

function spark(points) {
  const row = el("div", "spark");
  const recent = points || [];
  const healthy = recent.filter((point) => point.healthy).length;
  row.setAttribute("role", "img");
  row.setAttribute(
    "aria-label",
    recent.length
      ? `${healthy} of ${recent.length} recent checks responded as expected`
      : "No recent checks",
  );
  recent.forEach((point) => {
    const bar = el("span", point.healthy ? "hit" : "miss");
    const http = point.http_status == null ? "no HTTP status" : `HTTP ${point.http_status}`;
    const latency = point.latency_ms == null ? "" : `, ${point.latency_ms} ms`;
    bar.title = `${formatUtc(point.checked_at)} · ${CLASS_LABEL[point.classification] || point.classification} · ${http}${latency}`;
    row.append(bar);
  });
  return row;
}

function renderVantage(id, view, limit, staleAfterMinutes) {
  const stale = view.stale || clockStale(view.checked_at, staleAfterMinutes);
  const block = el("div", stale ? "vantage stale" : "vantage");
  const line = el("div", "vantage-line");
  const name = el("div", "vantage-name", view.label || id);
  if (stale) name.append(document.createTextNode(" · stale"));
  line.append(name, badge(stale ? "unknown" : view.status));
  const http = view.http_status == null ? "—" : String(view.http_status);
  const latency = view.latency_ms == null ? "—" : `${view.latency_ms} ms`;
  const failures = view.consecutive_failures > 0 ? ` · ${view.consecutive_failures} consecutive` : "";
  const metrics = el(
    "p",
    "metrics",
    `${http} ${CLASS_LABEL[view.classification] || view.classification || ""} · ${latency} · ${uptimeLabel(view, limit)}${failures}`,
  );
  const when = el(
    "p",
    "checked",
    view.checked_at ? `${formatUtc(view.checked_at)} · ${formatLocal(view.checked_at)} your time · ${ageLabel(view.checked_at)}` : "",
  );
  block.append(line, metrics, spark(view.recent), when);
  if (view.error) block.append(el("p", "checked", view.error));
  return { block, stale };
}

function displayedStatus(gateway, staleAfterMinutes) {
  const views = Object.values(gateway.vantages || {});
  if (!views.length) return { status: gateway.status || "unknown", summary: gateway.summary || "" };
  const allStale = views.every((view) => view.stale || clockStale(view.checked_at, staleAfterMinutes));
  if (allStale) {
    return {
      status: "unknown",
      summary: "The last check is outside the freshness window, so this is not a current signal.",
    };
  }
  return { status: gateway.status || "unknown", summary: gateway.summary || "" };
}

function renderCard(gateway, limit, staleAfterMinutes) {
  const shown = displayedStatus(gateway, staleAfterMinutes);
  const card = el("article", `card ${shown.status}`);
  const top = el("div", "card-top");
  const titles = el("div");
  titles.append(el("p", "provider", gateway.provider || ""));
  titles.append(el("h4", null, gateway.name || gateway.id));
  top.append(titles, badge(shown.status));
  card.append(top);
  if (gateway.description) card.append(el("p", "description", gateway.description));
  if (shown.summary) card.append(el("p", "summary", shown.summary));
  const link = document.createElement("a");
  link.className = "endpoint";
  link.href = gateway.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = gateway.url;
  card.append(link);
  const vantages = gateway.vantages || {};
  const fresh = [];
  const inactive = [];
  Object.keys(vantages).forEach((id) => {
    const rendered = renderVantage(id, vantages[id], limit, staleAfterMinutes);
    if (rendered.stale) inactive.push({ id, view: vantages[id], block: rendered.block });
    else fresh.push(rendered.block);
  });
  const visible = fresh.length ? fresh : inactive.map((item) => item.block);
  visible.forEach((block) => card.append(block));
  if (fresh.length && inactive.length) {
    const labels = inactive.map((item) => item.view.label || item.id).join(", ");
    card.append(el("p", "checked", `Inactive ${inactive.length === 1 ? "vantage" : "vantages"}: ${labels}`));
  }
  return card;
}

function renderFreshness(status) {
  freshnessRoot.replaceChildren();
  if (freshnessSection) freshnessSection.hidden = activeTab !== "eo";
  if (skipLink) skipLink.href = activeTab === "eo" ? "#freshness" : "#gateways";
  if (activeTab !== "eo") return;
  const freshness = status.freshness || {};
  const streams = freshness.streams || [];
  if (!streams.length) {
    freshnessRoot.append(el("p", "empty", "Freshness checks have not reported yet."));
    return;
  }
  const table = document.createElement("table");
  table.className = "freshness-table";
  const caption = document.createElement("caption");
  const overall = freshness.overall || {};
  caption.textContent = overall.status
    ? `Catalog freshness is ${FRESHNESS_LABEL[overall.status] || overall.status}.`
    : "Latest granule timestamps from public catalogs.";
  table.append(caption);
  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  ["Stream", "Provider", "Latest granule (UTC)", "Age", "Status", "Source"].forEach((label) => {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    headRow.append(cell);
  });
  head.append(headRow);
  table.append(head);
  const body = document.createElement("tbody");
  streams.forEach((stream) => {
    const row = document.createElement("tr");
    row.className = stream.status || "unknown";
    const name = document.createElement("td");
    name.append(el("strong", null, stream.name || stream.id));
    if (stream.collection) name.append(el("div", "collection", stream.collection));
    const provider = el("td", null, stream.provider || "");
    const latest = el(
      "td",
      "stamp",
      stream.latest_datetime ? formatUtc(stream.latest_datetime) : "—",
    );
    const age = el("td", "age", formatAgeHours(stream.age_hours));
    const statusCell = document.createElement("td");
    statusCell.append(freshnessBadge(stream.status));
    const source = document.createElement("td");
    if (stream.source_url) {
      const link = document.createElement("a");
      link.href = stream.source_url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = stream.collection || "Collection";
      source.append(link);
    } else {
      source.textContent = "—";
    }
    row.append(name, provider, latest, age, statusCell, source);
    if (stream.error) row.title = stream.error;
    body.append(row);
  });
  table.append(body);
  freshnessRoot.append(table);
}

function renderGateways(status) {
  groupsRoot.replaceChildren();
  if (gatewaysTitle) {
    gatewaysTitle.textContent = activeTab === "bathymetry" ? "Bathymetry gateways" : "Gateways";
  }
  const staleAfter = status.stale_after_minutes || 60;
  const limit = status.history_limit_per_vantage || 672;
  const grouped = new Map((status.groups || []).map((group) => [group.id, { ...group, gateways: [] }]));
  const extras = [];
  gatewaysForTab(status, activeTab).forEach((gateway) => {
    const bucket = grouped.get(gateway.group);
    if (bucket) bucket.gateways.push(gateway);
    else extras.push(gateway);
  });
  const sections = [...grouped.values()].filter((group) => group.gateways.length);
  if (extras.length) sections.push({ id: "other", title: "Other", gateways: extras });
  if (!sections.length) {
    groupsRoot.append(el("p", "empty", "No gateways in the latest snapshot."));
    return;
  }
  sections.forEach((group) => {
    const section = el("section", "group");
    section.append(el("h3", null, group.title || group.id));
    const cards = el("div", "cards");
    group.gateways.forEach((gateway) => cards.append(renderCard(gateway, limit, staleAfter)));
    section.append(cards);
    groupsRoot.append(section);
  });
}

function incidentDomain(transition, status) {
  if (transition.stream_id) return "eo";
  const gateway = (status.gateways || []).find((item) => item.id === transition.gateway_id);
  return gatewayDomain(gateway || { domain: transition.domain });
}

function renderIncidents(status) {
  incidentList.replaceChildren();
  const transitions = [...(status.transitions || [])]
    .reverse()
    .filter((transition) => incidentDomain(transition, status) === activeTab);
  if (!transitions.length) {
    const item = el("li", "incident");
    item.append(
      el(
        "p",
        "empty",
        "No state changes recorded yet. A single failed check stays at degraded and does not open an incident.",
      ),
    );
    incidentList.append(item);
    return;
  }
  transitions.slice(0, 20).forEach((transition) => {
    const item = el("li", "incident");
    const top = el("div", "incident-top");
    const time = document.createElement("time");
    time.dateTime = transition.at || "";
    time.textContent = transition.at
      ? `${formatUtc(transition.at)} · ${formatLocal(transition.at)}`
      : "";
    top.append(time);
    top.append(el("strong", null, transition.gateway_name || transition.gateway_id || "Gateway"));
    top.append(
      el(
        "span",
        "transition",
        `${STATUS_LABEL[transition.from_status] || FRESHNESS_LABEL[transition.from_status] || transition.from_status} → ${STATUS_LABEL[transition.to_status] || FRESHNESS_LABEL[transition.to_status] || transition.to_status}`,
      ),
    );
    if (transition.rss) top.append(el("span", "feed-flag", "In the incident feed"));
    item.append(top);
    if (transition.summary) item.append(el("p", "summary", transition.summary));
    incidentList.append(item);
  });
}

function render(status) {
  currentStatus = status;
  renderTabs(status);
  renderBanner(status);
  renderFreshness(status);
  renderGateways(status);
  renderIncidents(status);
}

function applyTab(tab, updateHash) {
  activeTab = TAB_IDS.includes(tab) ? tab : "eo";
  if (updateHash) {
    const next = `#${activeTab}`;
    if (location.hash !== next) history.replaceState(null, "", next);
  }
  if (currentStatus) render(currentStatus);
}

async function load() {
  const response = await fetch(`data/status.json?ts=${Date.now()}`, { cache: "no-store" });
  if (!response.ok) throw new Error(`status.json returned HTTP ${response.status}`);
  return response.json();
}

async function refresh() {
  try {
    render(await load());
  } catch (error) {
    banner.className = "banner banner-unknown";
    bannerTitle.textContent = "Status data is not available";
    bannerDetail.textContent = error instanceof Error ? error.message : "The latest snapshot could not be read.";
    bannerMeta.textContent = "";
  }
}

document.querySelector("#refresh").addEventListener("click", refresh);
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", (event) => {
    event.preventDefault();
    applyTab(tabFromHash(tab.getAttribute("href")), true);
  });
});
window.addEventListener("hashchange", () => {
  applyTab(tabFromHash(location.hash), false);
});
activeTab = tabFromHash(location.hash);
refresh();
setInterval(refresh, 5 * 60 * 1000);
