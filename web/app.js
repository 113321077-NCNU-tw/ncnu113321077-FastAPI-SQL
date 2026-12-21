const state = {
  user: null,
  categories: [],
  leafCategories: [],
  selectedCid: 0,
  selectedAid: null,
  serverTimeOffsetMs: 0,
  myDevices: [],
  lastBidAlert: null,
};

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 3500);
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (opts.body && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch("/api" + path, { credentials: "same-origin", ...opts, headers });
  const srv = res.headers.get("X-Server-Time");
  if (srv) state.serverTimeOffsetMs = Number(srv) - Date.now();
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data.errors ? `${data.detail}：${data.errors.join("、")}` : data.detail || `HTTP ${res.status}`;
    const err = new Error(msg);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function fmtTime(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString("zh-TW", { hour12: false });
}

function fmtRemain(endIso, status) {
  if (status !== "Active") return status;
  const ms = new Date(endIso).getTime() - (Date.now() + state.serverTimeOffsetMs);
  if (ms <= 0) return "結標處理中…";
  const s = Math.floor(ms / 1000);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return d > 0 ? `剩 ${d}天 ${h}時 ${m}分` : `剩 ${h}時 ${m}分 ${sec}秒`;
}

/* ==================== Auth ==================== */
async function refreshMe() {
  try {
    state.user = await api("/auth/me");
    $("#userLabel").textContent = `👤 ${state.user.DisplayName} (@${state.user.Account} / ${state.user.RoleName})`;
    $("#logoutBtn").style.display = "";
    $("#adminTabBtn").classList.toggle("hidden", state.user.RoleName !== "Admin");
    $("#adminSellOpts")?.classList.toggle("hidden", state.user.RoleName !== "Admin");
    state.myDevices = await api("/me/devices");
  } catch {
    state.user = null;
    state.myDevices = [];
    $("#userLabel").textContent = "尚未登入（可由右側下拉選單快速切換 Demo 帳號）";
    $("#logoutBtn").style.display = "none";
    $("#adminTabBtn").classList.add("hidden");
    $("#adminSellOpts")?.classList.add("hidden");
  }
}

$("#quickAccount").addEventListener("change", async (e) => {
  const acc = e.target.value;
  e.target.value = "";
  if (!acc) return;
  try {
    await api("/auth/login", { method: "POST", body: { account: acc, password: "Passw0rd!" } });
    await refreshMe();
    toast(`已切換登入為 ${acc}`);
    await loadCategories();
    await loadAuctionList();
    if (state.selectedAid) {
      loadAuctionDetail(state.selectedAid).catch(() => {
        $("#detailBody").innerHTML = `<div class="muted">請點選中間任一拍賣項目查看詳情。</div>`;
      });
    }
    loadMyCenter();
    if (state.user?.RoleName === "Admin") loadAdmin();
  } catch (err) {
    toast(err.message, true);
  }
});

$("#logoutBtn").addEventListener("click", async () => {
  await api("/auth/logout", { method: "POST" });
  await refreshMe();
  toast("已登出");
  await loadCategories();
  await loadAuctionList();
  if (state.selectedAid) {
    loadAuctionDetail(state.selectedAid).catch(() => {
      $("#detailBody").innerHTML = `<div class="muted">請點選中間任一拍賣項目查看詳情。</div>`;
    });
  }
});

/* ==================== Navigation ==================== */
document.querySelectorAll(".nav-tabs button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-tabs button").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const tab = btn.dataset.tab;
    ["market", "sell", "my", "admin"].forEach((t) => {
      $("#tab-" + t).classList.toggle("hidden", t !== tab);
    });
    if (tab === "my") loadMyCenter();
    if (tab === "admin") loadAdmin();
  });
});

/* ==================== Categories & Auction List ==================== */
async function loadCategories() {
  const tree = await api("/public/categorytree/rootid/0");
  state.categories = tree;
  state.leafCategories = tree.filter((c) => c.IsLeaf);
  const top = tree
    .filter((c) => c.ParentID === 0)
    .sort((a, b) => (a.SortOrder - b.SortOrder) || (a.cid - b.cid));

  const ul = $("#categoryList");
  const totalActive = top.reduce((s, c) => s + (c.ActiveCount || 0), 0);
  let html = `<li class="cat-item ${state.selectedCid === 0 ? "active" : ""}" data-cid="0">
    <span>全部商品</span><span class="badge">${totalActive}</span></li>`;
  for (const p of top) {
    html += `<li class="cat-item ${state.selectedCid === p.cid ? "active" : ""}" data-cid="${p.cid}">
      <span>📁 ${esc(p.Name)}</span><span class="badge">${p.ActiveCount ?? 0}</span></li>`;
    const subs = tree
      .filter((x) => x.ParentID === p.cid)
      .sort((a, b) => (a.SortOrder - b.SortOrder) || (a.cid - b.cid));
    for (const sub of subs) {
      html += `<li class="cat-item sub ${state.selectedCid === sub.cid ? "active" : ""}" data-cid="${sub.cid}">
        <span>└ ${esc(sub.Name)}</span></li>`;
    }
  }
  ul.innerHTML = html;
  ul.querySelectorAll(".cat-item").forEach((li) => {
    li.addEventListener("click", () => {
      state.selectedCid = Number(li.dataset.cid);
      loadCategories();
      loadAuctionList();
    });
  });

  // Populate leaf category selects for sell & device forms
  const opts = state.leafCategories
    .map((c) => `<option value="${c.cid}">${esc(c.NamePath.replace("全部/", ""))}</option>`)
    .join("");
  if (!$("#sellCategory").innerHTML) {
    $("#sellCategory").innerHTML = opts;
    $("#devCategory").innerHTML = opts;
    renderCategorySpecs($("#sellCategory").value, "#sellSpecsBox", true);
    renderCategorySpecs($("#devCategory").value, "#devSpecsBox", false);
  }
}

async function renderCategorySpecs(cid, boxSel, enforceReq) {
  const specs = await api(`/public/categoryspec/cid/${cid}`);
  $(boxSel).innerHTML = specs
    .map(
      (s) => `<label>${esc(s.Name)}${s.Unit ? ` (${esc(s.Unit)})` : ""}${s.IsRequired && enforceReq ? " *" : ""}
      <input data-spec-key="${esc(s.SpecKey)}" ${s.IsRequired && enforceReq ? "required" : ""}
             placeholder="${s.DataType === "number" ? "請填數字" : "請填文字"}" />
    </label>`
    )
    .join("");
}
$("#sellCategory").addEventListener("change", (e) => renderCategorySpecs(e.target.value, "#sellSpecsBox", true));
$("#devCategory").addEventListener("change", (e) => renderCategorySpecs(e.target.value, "#devSpecsBox", false));

async function loadAuctionList() {
  const box = $("#auctionList");
  try {
    const status = $("#filterStatus").value;
    const sort = $("#filterSort").value;
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (sort) qs.set("sort", sort);
    const rows = await api(`/public/auctionlist/cid/${state.selectedCid}?${qs}`);
    if (!rows.length) {
      box.innerHTML = `<div class="muted">此篩選條件下沒有拍賣。</div>`;
      return;
    }
    box.innerHTML = rows
      .map(
        (r) => `<div class="auction-row ${r.aid === state.selectedAid ? "selected" : ""}" data-aid="${r.aid}">
        <img src="${esc(r.CoverImage || "https://placehold.co/160x120/png?text=No+Image")}" alt="" />
        <div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            <span class="badge ${r.Status}">${r.Status}</span>
            ${r.IsTest ? `<span class="badge test">🧪 測試用 (僅Admin)</span>` : ""}
            ${r.BiddingPaused ? `<span class="badge paused">⏸️ 暫停競標</span>` : ""}
            <strong>#${r.aid} ${esc(r.Title)}</strong>
          </div>
          <div class="muted">分類：${esc(r.CategoryName)}｜賣家：${esc(r.SellerName)}｜出價 ${r.BidCount} 次・留言 ${r.CommentCount} 則${
            r.ExtendCount ? `・已延標 ${r.ExtendCount} 次` : ""
          }</div>
          <div class="muted" data-end="${r.EndTime}" data-status="${r.Status}">${fmtRemain(r.EndTime, r.Status)}（結標：${fmtTime(r.EndTime)}）</div>
        </div>
        <div style="text-align:right;">
          <div class="price">NT$ ${r.Price.toLocaleString()}</div>
          <div class="muted">${r.BidCount ? "目前最高" : "起標價"}</div>
        </div>
      </div>`
      )
      .join("");

    box.querySelectorAll(".auction-row").forEach((el) => {
      el.addEventListener("click", () => {
        state.selectedAid = Number(el.dataset.aid);
        loadAuctionList();
        loadAuctionDetail(state.selectedAid);
      });
    });

    const stillVisible = rows.some((r) => r.aid === state.selectedAid);
    if ((!state.selectedAid || !stillVisible) && rows.length) {
      state.selectedAid = rows[0].aid;
      loadAuctionList();
      loadAuctionDetail(state.selectedAid);
    }
  } catch (err) {
    box.innerHTML = `<div class="muted">載入拍賣列表失敗：${esc(err.message)}</div>`;
    toast(err.message, true);
  }
}
$("#filterStatus").addEventListener("change", loadAuctionList);
$("#filterSort").addEventListener("change", loadAuctionList);

function renderBidAlertHtml(alert) {
  if (!alert) return "";
  const d = alert.data || {};
  const badge = d.outbid_by_rapid_jump
    ? `⚡ <strong>毫秒級大幅跳價超越（間隔 ${esc(d.prev_bid_delta_ms ?? "?")} ms、跳漲 NT$ ${Number(d.price_jump_amount || 0).toLocaleString()}）</strong>`
    : `⚠️ <strong>出價落後通知</strong>`;
  const curTxt = d.latest_auction?.CurrentPrice != null ? `NT$ ${Number(d.latest_auction.CurrentPrice).toLocaleString()}` : "-";
  const minTxt = d.latest_auction?.MinNextBid != null ? `NT$ ${Number(d.latest_auction.MinNextBid).toLocaleString()}` : "-";
  const countTxt = d.user_failure_count != null ? `｜本商品累計失敗：${esc(d.user_failure_count)} 次` : "";
  return `${badge}<br />${esc(alert.message)}<br /><span class="muted" style="color:inherit;">已即時更新最高標價為 ${curTxt}（最低下次出價 ${minTxt}）${countTxt}</span>`;
}

/* ==================== Auction Detail ==================== */
async function loadAuctionDetail(aid, opts = {}) {
  if (!opts.keepAlert) {
    state.lastBidAlert = null;
  }
  const [a, bids, comments, specs, images] = await Promise.all([
    api(`/public/auction/aid/${aid}`),
    api(`/public/bids/aid/${aid}`),
    api(`/public/comments/aid/${aid}`),
    api(`/public/specs/aid/${aid}`),
    api(`/public/images/aid/${aid}`),
  ]);
  const [credit, compatRules] = await Promise.all([
    api(`/public/credit/mid/${a.SellerID}`),
    api(`/public/compatrules/cid/${a.CategoryID}`),
  ]);

  const targetCatNames = [...new Set(compatRules.map((r) => r.DeviceCategory))];
  const customCatOpts = targetCatNames
    .map((name) => {
      const found = state.leafCategories.find((c) => c.Name === name);
      return found ? `<option value="${found.cid}">${esc(name)}</option>` : "";
    })
    .join("");

  let quickSamples = [];
  if (a.CategoryPath.includes("電源") || a.CategoryPath.includes("機殼")) {
    quickSamples = ["4070s", "4070ts", "5090", "78x3d + B650 小板"];
  } else if (a.CategoryPath.includes("顯示卡")) {
    quickSamples = ["B650", "4070ts", "NR200 + GX850", "機殼 33.5公分 電供 750瓦", "機殼 22公分 電供 500W", "A7CR"];
  } else if (a.CategoryPath.includes("電腦零件")) {
    quickSamples = ["4070ts", "78x3d + D5", "B650 + D4", "147k + Z790", "  am - 5 腳位 "];
  } else if (a.CategoryPath.includes("攝影器材")) {
    quickSamples = ["A74", "2470GM2", "ソニー Eマウント 全幅", "R62", "Z63", "XT5"];
  } else if (a.CategoryPath.includes("影音設備")) {
    quickSamples = ["HD600", "耳擴 350 歐姆", "DAC 250ohm"];
  }
  const quickBtns = quickSamples
    .map((s) => `<button type="button" class="btn sm secondary compat-sample" data-sample="${esc(s)}">${esc(s)}</button>`)
    .join("");

  const reserveTag = !a.HasReserve
    ? `<span class="badge ok">無底價</span>`
    : a.ReserveMet
    ? `<span class="badge ok">已達底價</span>`
    : `<span class="badge warn">未達底價（金額不公開）</span>`;

  const savedDevOpts = state.myDevices.length
    ? state.myDevices.map((d) => `<option value="${d.DeviceID}">${esc(d.Name)} (${esc(d.CategoryName)})</option>`).join("")
    : "";
  const devOpts = `<option value="__custom__">✏️ 自訂輸入規格／關鍵字（免先新增設備）</option>${savedDevOpts}`;

  $("#detailBody").innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:start;gap:8px;">
      <div>
        <span class="badge ${a.Status}">${a.Status}</span>
        ${reserveTag}
        ${a.IsTest ? `<span class="badge test">🧪 測試用（僅 Admin 可檢視/使用）</span>` : ""}
        ${a.BiddingPaused ? `<span class="badge paused">⏸️ 已暫停競標服務</span>` : ""}
        <h3 style="margin:6px 0;">#${a.aid} ${esc(a.Title)}</h3>
      </div>
      <div class="price" id="detailPrice">NT$ ${(a.CurrentPrice ?? a.StartPrice).toLocaleString()}</div>
    </div>
    <p style="margin:6px 0;font-size:.9rem;">${esc(a.Description || "（無說明）")}</p>

    ${
      images.length
        ? `<div style="display:flex;gap:8px;overflow-x:auto;margin:8px 0;">
            ${images.map((g) => `<img src="${esc(g.ImageURL)}" style="height:90px;border-radius:6px;border:1px solid var(--line);" />`).join("")}
          </div>`
        : `<div class="muted">（尚無審核通過之圖片）</div>`
    }

    <div class="kv-grid detail-section">
      <div><strong>分類：</strong>${esc(a.CategoryPath)}</div>
      <div><strong>品況：</strong>${esc(a.ItemCondition)}</div>
      <div><strong>原廠品牌/型號：</strong>${esc(a.OriginalBrand)} ${esc(a.OriginalModel)}</div>
      <div><strong>原廠連結：</strong><a href="${esc(a.OriginalURL)}" target="_blank" rel="noopener">官方頁面 ↗</a></div>
      <div><strong>起標 / 加價：</strong>$${a.StartPrice} / +$${a.BidIncrement}</div>
      <div><strong>最低下次出價：</strong><span id="detailMinNextBid">$${a.MinNextBid.toLocaleString()}</span></div>
      <div><strong>原定結標：</strong>${fmtTime(a.OriginalEndTime)}</div>
      <div><strong>目前結標：</strong>${fmtTime(a.EndTime)}（延標 ${a.ExtendCount}/${a.MaxExtendCount}）</div>
      <div style="grid-column:1/-1;">
        <strong>賣家信用 (vd_member_credit)：</strong>${esc(credit.DisplayName)} —
        刊登 ${credit.ListingCount} 件・成交 ${credit.SoldCount} 次・買入 ${credit.BoughtCount} 次・
        <span style="color:${credit.AbandonCount ? "var(--bad)" : "inherit"}">棄標 ${credit.AbandonCount} 次</span>
      </div>
      ${a.WinnerMask ? `<div style="grid-column:1/-1;"><strong>得標帳號：</strong>${esc(a.WinnerMask)}（交易狀態：${esc(a.DealStatus)}）</div>` : ""}
    </div>

    <div class="detail-section">
      <strong>商品規格 (vd_itemspec)</strong>
      <div class="kv-grid" style="margin-top:6px;">
        ${specs.length ? specs.map((s) => `<div>${esc(s.Name)}：<strong>${esc(s.Value)}${esc(s.Unit || "")}</strong></div>`).join("") : `<div class="muted">無規格資料</div>`}
      </div>
    </div>

    <!-- AI 建議：器材相容性檢查 -->
    <div class="detail-section">
      <strong>🤖 器材相容性檢查 (fn_CheckCompatibility)</strong>
      <div style="margin-top:8px;padding:10px;background:#f8fafc;border:1px solid var(--line);border-radius:8px;">
        <div style="display:flex;gap:6px;">
          <select id="compatDeviceSel" style="flex:1;">${devOpts}</select>
          <button class="btn sm" id="compatBtn">檢查相容性</button>
        </div>

        <div id="compatCustomBox" style="margin-top:8px;padding-top:8px;border-top:1px dashed var(--line);">
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <input id="compatFreeText" style="flex:1;min-width:190px;" placeholder="自行輸入型號、簡稱或含單位數值（例：B650 + D4、4070s 750W、A74、R62）…" />
            <button class="btn sm secondary" id="compatCustomBtn">智慧比對</button>
          </div>
          ${
            quickBtns
              ? `<div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;margin-top:6px;">
                  <span class="muted">範例測試：</span>${quickBtns}
                 </div>`
              : ""
          }
          <div style="display:flex;gap:6px;margin-top:6px;flex-wrap:wrap;">
            <select id="compatCustomCat" style="flex:1;min-width:140px;">
              <option value="0">自動偵測適用設備分類</option>
              ${customCatOpts}
            </select>
            <select id="compatTolerance" title="數值規格（如瓦數、顯卡長度）容錯空間">
              <option value="0">數值容錯：0%（嚴格）</option>
              <option value="5">數值容錯：±5%</option>
              <option value="10">數值容錯：±10%</option>
            </select>
          </div>
          <div id="compatCustomSpecs" class="form-grid" style="margin-top:6px;"></div>
        </div>
      </div>
      <div id="compatResult" class="muted" style="margin-top:6px;">支援多餘空白、全形字元、大小寫、中英日同義詞、常見簡稱與單位換算（顯卡簡稱瓦數/卡長僅以黃字提示參考範圍，不直接判定相容）。</div>
    </div>

    <!-- 出價區 -->
    ${
      a.Status === "Active"
        ? `<div class="bid-box">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
              <strong>${
                a.BiddingPaused
                  ? "⏸️ 此商品已暫停競標服務（僅開放檢視與相容性檢查）"
                  : `⚡ 立即出價 (sp_PlaceBid — UPDLOCK+HOLDLOCK 防併發衝突，結標前 ${a.ExtendWindowSec} 秒內出價自動延標 ${a.ExtendSec} 秒)`
              }</strong>
              ${
                state.user?.RoleName === "Admin"
                  ? `<button type="button" class="btn sm secondary" id="togglePauseBtn">${
                      a.BiddingPaused ? "▶️ 恢復競標服務" : "⏸️ 暫停競標服務"
                    }</button>`
                  : ""
              }
            </div>
            ${
              a.BiddingPaused
                ? ""
                : `<div id="bidAlertBanner" class="bid-alert ${state.lastBidAlert?.aid === aid ? (state.lastBidAlert.data?.outbid_by_rapid_jump ? "rapid-jump" : "") : "hidden"}">${state.lastBidAlert?.aid === aid ? renderBidAlertHtml(state.lastBidAlert) : ""}</div>
                   <div style="display:flex;gap:6px;margin-top:6px;">
                    <input type="number" id="bidAmount" value="${a.MinNextBid}" min="${a.MinNextBid}" step="${a.BidIncrement}" style="flex:1;" />
                    <button class="btn" id="bidBtn">出價</button>
                   </div>`
            }
          </div>`
        : ""
    }

    <!-- 透明出價紀錄 -->
    <div class="detail-section">
      <strong>透明出價紀錄 (vd_bidhistory) — 共 <span id="detailBidCount">${a.BidCount}</span> 次</strong>
      <div class="list-scroll" style="margin-top:6px;">
        ${
          bids.length
            ? bids
                .map(
                  (b) => `<div class="row">
                  <span>${b.IsHighest ? "👑 " : ""}${esc(b.BidderMask)}</span>
                  <strong>NT$ ${b.Amount.toLocaleString()}</strong>
                  <span class="muted">${fmtTime(b.BidTime)}</span>
                </div>`
                )
                .join("")
            : `<div class="muted">尚無人出價</div>`
        }
      </div>
    </div>

    <!-- 透明留言紀錄 -->
    <div class="detail-section">
      <strong>留言討論 (vd_comment) — 顯示全部 ${a.CommentCount} 則（不吃留言、隱藏仍計數）</strong>
      <div class="list-scroll" style="margin-top:6px;">
        ${
          comments.length
            ? comments
                .map(
                  (c) => `<div class="row" style="flex-direction:column;gap:2px;">
                  <div>
                    <strong>${esc(c.AuthorName)}</strong>
                    ${c.IsSeller ? `<span class="badge Sold">賣家</span>` : ""}
                    <span class="muted">${fmtTime(c.CreatedAt)}</span>
                  </div>
                  <div style="${c.IsHidden ? "color:var(--muted);font-style:italic;" : ""}">${esc(c.Content)}</div>
                </div>`
                )
                .join("")
            : `<div class="muted">尚無留言</div>`
        }
      </div>
      <div style="display:flex;gap:6px;margin-top:6px;">
        <input id="commentInput" placeholder="輸入提問或留言（公開透明紀錄）…" style="flex:1;" />
        <button class="btn sm secondary" id="commentBtn">送出留言</button>
      </div>
    </div>

    <!-- 檢舉/申訴管道 -->
    <div class="detail-section">
      <details>
        <summary style="cursor:pointer;font-size:.86rem;color:var(--muted);">🚩 檢舉不實商品 / 提出棄標申訴 (sp_CreateReport)</summary>
        <div style="display:flex;gap:6px;margin-top:6px;flex-wrap:wrap;">
          <select id="reportType">
            <option value="FakeItem">商品資訊不實 (FakeItem)</option>
            <option value="InvalidImage">圖片無效/盜圖 (InvalidImage)</option>
            <option value="Abandon">得標者失聯/棄標 (Abandon)</option>
            <option value="Other">其他 (Other)</option>
          </select>
          <input id="reportContent" placeholder="說明原因…" style="flex:1;" />
          <button class="btn sm danger" id="reportBtn">送出申訴</button>
        </div>
      </details>
    </div>
  `;

  $("#bidBtn")?.addEventListener("click", async () => {
    try {
      const amount = Number($("#bidAmount").value);
      const res = await api(`/auctions/${aid}/bids`, { method: "POST", body: { amount } });
      state.lastBidAlert = null;
      toast(res.Extended ? `出價成功 NT$${amount}（已觸發延標保護！）` : `出價成功 NT$${amount}`);
      loadAuctionList();
      loadAuctionDetail(aid);
    } catch (err) {
      if (err.status === 409 && err.data?.latest_auction) {
        const latest = err.data.latest_auction;
        state.lastBidAlert = { aid, data: err.data, message: err.message };
        const priceEl = $("#detailPrice");
        const minEl = $("#detailMinNextBid");
        const countEl = $("#detailBidCount");
        const inputEl = $("#bidAmount");
        const bannerEl = $("#bidAlertBanner");
        if (priceEl && latest.CurrentPrice != null) {
          priceEl.textContent = `NT$ ${Number(latest.CurrentPrice).toLocaleString()}`;
          priceEl.classList.remove("price-flash");
          void priceEl.offsetWidth;
          priceEl.classList.add("price-flash");
        }
        if (minEl && latest.MinNextBid != null) {
          minEl.textContent = `$${Number(latest.MinNextBid).toLocaleString()}`;
        }
        if (countEl && latest.BidCount != null) {
          countEl.textContent = String(latest.BidCount);
        }
        if (inputEl && latest.MinNextBid != null) {
          inputEl.min = String(latest.MinNextBid);
          inputEl.value = String(latest.MinNextBid);
        }
        if (bannerEl) {
          bannerEl.className = "bid-alert" + (err.data.outbid_by_rapid_jump ? " rapid-jump" : "");
          bannerEl.innerHTML = renderBidAlertHtml(state.lastBidAlert);
        }
        toast(err.message, true);
        loadAuctionList();
        loadAuctionDetail(aid, { keepAlert: true });
        return;
      }
      toast(err.message, true);
    }
  });

  $("#togglePauseBtn")?.addEventListener("click", async () => {
    try {
      const nextPaused = !a.BiddingPaused;
      await api(`/admin/auctions/${aid}/bidding-pause`, {
        method: "POST",
        body: { bidding_paused: nextPaused },
      });
      toast(nextPaused ? "已暫停此商品競標服務" : "已恢復此商品競標服務");
      loadCategories();
      loadAuctionList();
      loadAuctionDetail(aid);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#commentBtn")?.addEventListener("click", async () => {
    try {
      const content = $("#commentInput").value;
      await api(`/auctions/${aid}/comments`, { method: "POST", body: { content } });
      toast("留言已送出");
      loadAuctionList();
      loadAuctionDetail(aid);
    } catch (err) {
      toast(err.message, true);
    }
  });

  function renderCompatResult(res) {
    const items = (res.details || [])
      .map((d) => {
        const isWarn = d.MatchNote && (d.MatchNote.includes("⚠️") || d.Result === "資料不足");
        const noteHtml = d.MatchNote
          ? `<div class="${isWarn ? "compat-hint-warn" : "compat-hint-ok"}">${isWarn ? "" : "✨ "}${esc(d.MatchNote)}</div>`
          : "";
        return `<li style="margin-bottom:6px;">
          <span class="badge ${esc(d.Result)}">${esc(d.Result)}</span>
          ${d.DeviceCategoryName ? `<span class="badge">${esc(d.DeviceCategoryName)}</span>` : ""}
          ${esc(d.Reason)}
          ${noteHtml}
        </li>`;
      })
      .join("");
    $("#compatResult").innerHTML = `
      <div>整體判定：<span class="badge ${esc(res.overall)}">${esc(res.overall)}</span> — ${esc(res.summary)}</div>
      ${items ? `<ul style="margin:6px 0 0 18px;padding:0;list-style:none;">${items}</ul>` : ""}`;
  }

  $("#compatDeviceSel")?.addEventListener("change", (e) => {
    const isCustom = e.target.value === "__custom__";
    $("#compatCustomBox")?.classList.toggle("hidden", !isCustom);
  });

  $("#compatCustomCat")?.addEventListener("change", (e) => {
    const cid = Number(e.target.value);
    if (cid > 0) renderCategorySpecs(cid, "#compatCustomSpecs", false);
    else $("#compatCustomSpecs").innerHTML = "";
  });

  async function runCustomCompatCheck() {
    try {
      const catId = Number($("#compatCustomCat")?.value || 0);
      const freeText = ($("#compatFreeText")?.value || "").trim();
      const tol = Number($("#compatTolerance")?.value || 0);
      const customSpecs = [...document.querySelectorAll("#compatCustomSpecs [data-spec-key]")]
        .map((el) => ({ key: el.dataset.specKey, value: el.value.trim() }))
        .filter((s) => s.value !== "");
      const res = await api(`/auctions/${aid}/compatibility/custom`, {
        method: "POST",
        body: { device_category_id: catId, free_text: freeText, specs: customSpecs, tolerance_pct: tol },
      });
      renderCompatResult(res);
    } catch (err) {
      toast(err.message, true);
    }
  }

  $("#compatCustomBtn")?.addEventListener("click", runCustomCompatCheck);
  $("#compatFreeText")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runCustomCompatCheck();
    }
  });
  $("#detailBody").querySelectorAll(".compat-sample").forEach((b) =>
    b.addEventListener("click", () => {
      if ($("#compatDeviceSel")) $("#compatDeviceSel").value = "__custom__";
      $("#compatCustomBox")?.classList.remove("hidden");
      $("#compatFreeText").value = b.dataset.sample;
      runCustomCompatCheck();
    })
  );

  $("#compatBtn")?.addEventListener("click", async () => {
    try {
      const deviceId = $("#compatDeviceSel").value;
      if (deviceId === "__custom__") {
        await runCustomCompatCheck();
        return;
      }
      const res = await api(`/auctions/${aid}/compatibility?device_id=${deviceId}`);
      renderCompatResult(res);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $("#reportBtn")?.addEventListener("click", async () => {
    try {
      await api(`/auctions/${aid}/reports`, {
        method: "POST",
        body: { report_type: $("#reportType").value, content: $("#reportContent").value },
      });
      toast("申訴已送出，管理員將於後台處理");
      $("#reportContent").value = "";
    } catch (err) {
      toast(err.message, true);
    }
  });
}

/* ==================== Sell Form ==================== */
$("#sellForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const specs = [...document.querySelectorAll("#sellSpecsBox [data-spec-key]")]
    .map((el) => ({ key: el.dataset.specKey, value: el.value.trim() }))
    .filter((s) => s.value !== "");
  const images = String(fd.get("images") || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const body = {
    category_id: Number($("#sellCategory").value),
    title: fd.get("title"),
    description: fd.get("description") || "",
    item_condition: fd.get("item_condition"),
    original_brand: fd.get("original_brand"),
    original_model: fd.get("original_model"),
    original_url: fd.get("original_url"),
    start_price: Number(fd.get("start_price")),
    reserve_price: fd.get("reserve_price") ? Number(fd.get("reserve_price")) : null,
    bid_increment: Number(fd.get("bid_increment")),
    duration_minutes: Number(fd.get("duration_minutes")),
    specs,
    images,
    is_test: Boolean(fd.get("is_test")),
    bidding_paused: fd.get("bidding_paused") ? true : null,
  };
  try {
    const r = await api("/auctions", { method: "POST", body });
    toast(`刊登成功！拍賣編號 #${r.AuctionID}`);
    state.selectedAid = r.AuctionID;
    document.querySelector('[data-tab="market"]').click();
    loadCategories();
    loadAuctionList();
    loadAuctionDetail(r.AuctionID);
  } catch (err) {
    toast(err.message, true);
  }
});

/* ==================== My Center ==================== */
async function loadMyCenter() {
  if (!state.user) {
    $("#myDevicesList").innerHTML = `<div class="muted">請先由右上角登入。</div>`;
    $("#myBidsList").innerHTML = "";
    $("#myListingsList").innerHTML = "";
    $("#myDealsList").innerHTML = "";
    return;
  }
  const [devices, bids, listings, deals] = await Promise.all([
    api("/me/devices"),
    api("/me/bids"),
    api("/me/listings"),
    api("/me/deals"),
  ]);
  state.myDevices = devices;

  $("#myDevicesList").innerHTML = devices.length
    ? `<table><thead><tr><th>ID</th><th>名稱</th><th>分類</th><th>規格摘要</th><th></th></tr></thead><tbody>
      ${devices
        .map(
          (d) => `<tr>
          <td>#${d.DeviceID}</td><td>${esc(d.Name)}</td><td>${esc(d.CategoryName)}</td>
          <td>${esc(d.SpecSummary || "（未填規格）")}</td>
          <td><button class="btn sm danger" data-del-dev="${d.DeviceID}">刪除</button></td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">尚未建立設備。</div>`;

  $("#myDevicesList").querySelectorAll("[data-del-dev]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/me/devices/${b.dataset.delDev}`, { method: "DELETE" });
      toast("已刪除設備");
      loadMyCenter();
    })
  );

  $("#myBidsList").innerHTML = bids.length
    ? `<table><thead><tr><th>拍賣</th><th>狀態</th><th>目前最高</th><th>我的最高出價</th><th>出價次數</th><th>領先/得標</th></tr></thead><tbody>
      ${bids
        .map(
          (b) => `<tr>
          <td>#${b.aid} ${esc(b.Title)}</td>
          <td><span class="badge ${b.Status}">${b.Status}</span></td>
          <td>$${(b.CurrentPrice ?? 0).toLocaleString()}</td>
          <td>$${b.MyMaxBid.toLocaleString()}</td>
          <td>${b.MyBidCount}</td>
          <td>${b.IsWinner ? "🏆 得標" : b.IsLeading ? "👑 目前領先" : "落後"}</td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">尚無參與出價紀錄。</div>`;

  $("#myListingsList").innerHTML = listings.length
    ? `<table><thead><tr><th>拍賣</th><th>狀態</th><th>起標 / 底價 / 目前價</th><th>出價數</th><th>待審圖片</th><th>交易狀態</th></tr></thead><tbody>
      ${listings
        .map(
          (l) => `<tr>
          <td>#${l.aid} ${esc(l.Title)}</td>
          <td><span class="badge ${l.Status}">${l.Status}</span></td>
          <td>$${l.StartPrice} / ${l.ReservePrice ? "$" + l.ReservePrice : "-"} / $${l.CurrentPrice ?? "-"}</td>
          <td>${l.BidCount}</td>
          <td>${l.PendingImages}</td>
          <td>${l.DealStatus ? `<span class="badge ${l.DealStatus}">${l.DealStatus}</span> (${esc(l.BuyerName)})` : "-"}</td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">尚無刊登紀錄。</div>`;

  $("#myDealsList").innerHTML = deals.length
    ? `<table><thead><tr><th>交易ID</th><th>角色</th><th>拍賣商品</th><th>成交價</th><th>對手</th><th>狀態</th><th>操作</th></tr></thead><tbody>
      ${deals
        .map(
          (d) => `<tr>
          <td>#${d.DealID}</td>
          <td>${d.MyRole === "Seller" ? "賣方" : "買方"}</td>
          <td>#${d.aid} ${esc(d.Title)}</td>
          <td>NT$ ${d.FinalPrice.toLocaleString()}</td>
          <td>${esc(d.MyRole === "Seller" ? d.BuyerName : d.SellerName)}</td>
          <td><span class="badge ${d.Status}">${d.Status}</span> ${d.AbandonReason ? `<span class="muted">(${esc(d.AbandonReason)})</span>` : ""}</td>
          <td>
            ${
              d.Status === "Pending" && d.MyRole === "Seller"
                ? `<button class="btn sm ok" data-complete="${d.DealID}">確認完成交易</button>`
                : ""
            }
            ${
              d.Status === "Pending" && d.MyRole === "Buyer"
                ? `<button class="btn sm danger" data-abandon="${d.DealID}">宣告棄標</button>`
                : ""
            }
          </td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">尚無交易紀錄。</div>`;

  $("#myDealsList").querySelectorAll("[data-complete]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/deals/${b.dataset.complete}/complete`, { method: "POST" });
      toast("已確認交易完成！");
      loadMyCenter();
    })
  );
  $("#myDealsList").querySelectorAll("[data-abandon]").forEach((b) =>
    b.addEventListener("click", async () => {
      const reason = prompt("請輸入棄標原因（將公開紀錄於買家信用）：", "臨時無法購買");
      if (!reason) return;
      await api(`/deals/${b.dataset.abandon}/abandon`, { method: "POST", body: { reason } });
      toast("已登記棄標");
      loadMyCenter();
    })
  );
}

$("#deviceForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const specs = [...document.querySelectorAll("#devSpecsBox [data-spec-key]")]
    .map((el) => ({ key: el.dataset.specKey, value: el.value.trim() }))
    .filter((s) => s.value !== "");
  try {
    await api("/me/devices", {
      method: "POST",
      body: { category_id: Number($("#devCategory").value), name: fd.get("name"), specs },
    });
    toast("已新增設備");
    e.target.reset();
    loadMyCenter();
  } catch (err) {
    toast(err.message, true);
  }
});

/* ==================== Admin ==================== */
async function loadAdmin() {
  if (state.user?.RoleName !== "Admin") return;
  const [imgs, reports, auctions] = await Promise.all([
    api("/admin/images/pending"),
    api("/admin/reports"),
    api("/admin/auctions"),
  ]);

  $("#adminImagesList").innerHTML = imgs.length
    ? `<table><thead><tr><th>圖片</th><th>拍賣</th><th>賣家</th><th>操作</th></tr></thead><tbody>
      ${imgs
        .map(
          (g) => `<tr>
          <td><a href="${esc(g.ImageURL)}" target="_blank"><img src="${esc(g.ImageURL)}" style="height:48px;border-radius:4px;" /></a></td>
          <td>#${g.aid} ${esc(g.Title)}</td>
          <td>${esc(g.SellerName)}</td>
          <td>
            <button class="btn sm ok" data-img-ok="${g.ImageID}">核准</button>
            <button class="btn sm danger" data-img-no="${g.ImageID}">退回</button>
          </td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">目前沒有待審核圖片。</div>`;

  $("#adminImagesList").querySelectorAll("[data-img-ok]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/admin/images/${b.dataset.imgOk}/review`, { method: "POST", body: { approve: true } });
      toast("圖片已核准");
      loadAdmin();
    })
  );
  $("#adminImagesList").querySelectorAll("[data-img-no]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/admin/images/${b.dataset.imgNo}/review`, {
        method: "POST",
        body: { approve: false, reason: "非實品有效圖片" },
      });
      toast("圖片已退回");
      loadAdmin();
    })
  );

  $("#adminReportsList").innerHTML = reports.length
    ? `<table><thead><tr><th>ID</th><th>類型</th><th>拍賣</th><th>申訴人</th><th>內容</th><th>狀態/處理結果</th><th>操作</th></tr></thead><tbody>
      ${reports
        .map(
          (r) => `<tr>
          <td>#${r.ReportID}</td>
          <td>${esc(r.ReportType)}</td>
          <td>#${r.aid} ${esc(r.Title)}</td>
          <td>${esc(r.ReporterName)}</td>
          <td>${esc(r.Content)}</td>
          <td><span class="badge ${r.Status}">${r.Status}</span> ${esc(r.Resolution || "")}</td>
          <td>
            ${
              r.Status === "Open"
                ? `<button class="btn sm ok" data-rep="${r.ReportID}" data-ab="${r.ReportType === "Abandon" ? 1 : 0}">成立${
                    r.ReportType === "Abandon" ? "+判棄標" : ""
                  }</button>
                   <button class="btn sm secondary" data-rep-rej="${r.ReportID}">駁回</button>`
                : "-"
            }
          </td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">目前沒有檢舉或申訴。</div>`;

  $("#adminReportsList").querySelectorAll("[data-rep]").forEach((b) =>
    b.addEventListener("click", async () => {
      const mark = b.dataset.ab === "1";
      await api(`/admin/reports/${b.dataset.rep}/resolve`, {
        method: "POST",
        body: { status: "Resolved", resolution: "管理員查證屬實", mark_abandoned: mark },
      });
      toast("申訴已處理");
      loadAdmin();
    })
  );
  $("#adminReportsList").querySelectorAll("[data-rep-rej]").forEach((b) =>
    b.addEventListener("click", async () => {
      await api(`/admin/reports/${b.dataset.repRej}/resolve`, {
        method: "POST",
        body: { status: "Rejected", resolution: "證據不足", mark_abandoned: false },
      });
      toast("已駁回申訴");
      loadAdmin();
    })
  );

  $("#adminAuctionsList").innerHTML = auctions.length
    ? `<table><thead><tr><th>拍賣</th><th>分類 / 賣家</th><th>權限</th><th>競標狀態</th><th>出價 / 價格</th><th>操作</th></tr></thead><tbody>
      ${auctions
        .map(
          (a) => `<tr>
          <td><span class="badge ${a.Status}">${a.Status}</span> #${a.aid} ${esc(a.Title)}</td>
          <td>${esc(a.CategoryName)} / ${esc(a.SellerName)}</td>
          <td>${a.IsTest ? `<span class="badge test">🧪 測試用 (僅Admin)</span>` : `<span class="badge">公開商品</span>`}</td>
          <td>${a.BiddingPaused ? `<span class="badge paused">⏸️ 暫停競標</span>` : `<span class="badge ok">開放競標</span>`}</td>
          <td>NT$ ${a.Price.toLocaleString()} (${a.BidCount} 次)</td>
          <td style="white-space:nowrap;">
            <button class="btn sm ${a.BiddingPaused ? "ok" : "secondary"}" data-pause-aid="${a.aid}" data-pause-val="${a.BiddingPaused ? 0 : 1}">${
              a.BiddingPaused ? "恢復競標" : "暫停競標"
            }</button>
            <button class="btn sm secondary" data-test-aid="${a.aid}" data-test-val="${a.IsTest ? 0 : 1}" data-cur-pause="${a.BiddingPaused ? 1 : 0}">${
              a.IsTest ? "轉公開" : "設測試用"
            }</button>
          </td>
        </tr>`
        )
        .join("")}</tbody></table>`
    : `<div class="muted">目前沒有拍賣商品。</div>`;

  $("#adminAuctionsList").querySelectorAll("[data-pause-aid]").forEach((b) =>
    b.addEventListener("click", async () => {
      const aid = Number(b.dataset.pauseAid);
      const nextPaused = b.dataset.pauseVal === "1";
      await api(`/admin/auctions/${aid}/bidding-pause`, {
        method: "POST",
        body: { bidding_paused: nextPaused },
      });
      toast(nextPaused ? `#${aid} 已暫停競標服務` : `#${aid} 已恢復競標服務`);
      loadCategories();
      loadAuctionList();
      loadAdmin();
    })
  );

  $("#adminAuctionsList").querySelectorAll("[data-test-aid]").forEach((b) =>
    b.addEventListener("click", async () => {
      const aid = Number(b.dataset.testAid);
      const nextTest = b.dataset.testVal === "1";
      await api(`/admin/auctions/${aid}/bidding-pause`, {
        method: "POST",
        body: { bidding_paused: nextTest ? true : b.dataset.curPause === "1", is_test: nextTest },
      });
      toast(nextTest ? `#${aid} 已設為測試用商品（僅 Admin 可見且暫停競標）` : `#${aid} 已設為公開商品`);
      loadCategories();
      loadAuctionList();
      loadAdmin();
    })
  );
}

/* ==================== Live Countdown Timer ==================== */
setInterval(() => {
  document.querySelectorAll("[data-end]").forEach((el) => {
    el.textContent = `${fmtRemain(el.dataset.end, el.dataset.status)}（結標：${fmtTime(el.dataset.end)}）`;
  });
}, 1000);

/* ==================== Init ==================== */
(async () => {
  await refreshMe();
  await loadCategories();
  await loadAuctionList();
})();
