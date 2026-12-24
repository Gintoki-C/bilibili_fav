// ==UserScript==
// @name         B 站歌单收藏助手（油猴版）
// @namespace    bilibili-fav-helper
// @version      1.0.0
// @description  在 B 站页面内直接解析 Apple Music / 网易云音乐歌单，批量搜索并把高收藏量视频加入收藏夹，无需本地服务。
// @author       CodeFree-O
// @match        https://www.bilibili.com/*
// @run-at       document-idle
// @grant        GM_xmlhttpRequest
// @connect      music.apple.com
// @connect      geo.music.apple.com
// @connect      163cn.tv
// @connect      www.163cn.tv
// @connect      music.163.com
// @connect      y.music.163.com
// @connect      m.music.163.com
// ==/UserScript==

(function () {
  "use strict";

  // ===================== 常量 =====================
  var BILI_API = "https://api.bilibili.com";
  var NAV_API = BILI_API + "/x/web-interface/nav";
  var SEARCH_API_PLAIN = BILI_API + "/x/web-interface/search/type";
  var SEARCH_API_WBI = BILI_API + "/x/web-interface/wbi/search/type";
  var FOLDER_LIST_API = BILI_API + "/x/v3/fav/folder/created/list-all?up_mid={mid}";
  var FOLDER_ADD_API = BILI_API + "/x/v3/fav/folder/add";
  var FAV_IDS_API = BILI_API + "/x/v3/fav/resource/ids?media_id={media_id}&platform=web";
  var FAV_DEAL_API = BILI_API + "/x/v3/fav/resource/deal";

  var SEARCH_PAGE_SIZE = 42;
  var MAX_SONGS = 500;
  var MAX_MANUAL_KEYWORDS = 50;
  var MAX_KEYWORD_LENGTH = 100;
  var MAX_FOLDER_NAME_LENGTH = 50;
  var SEARCH_PAGE_DELAY_MS = 2500;
  var FAVORITE_DELAY_MS = 1500;
  var SEARCH_CONCURRENCY = 2;
  var DEFAULT_PRIORITY_KEYWORDS = ["百万级录音棚", "4K60FPS", "Hi-Res", "官方"];

  var APPLE_PLAYLIST_HOSTS = ["music.apple.com", "geo.music.apple.com"];
  var NETEASE_PLAYLIST_HOSTS = ["163cn.tv", "www.163cn.tv", "music.163.com", "y.music.163.com", "m.music.163.com"];
  var NETEASE_PLAYLIST_API = "https://music.163.com/api/v6/playlist/detail";
  var NETEASE_ACCOUNT_API = "https://music.163.com/api/nuser/account/get";
  var NETEASE_TIMEOUT_MS = 30000;

  var MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52
  ];

  var STATUS_LABELS = {
    selected: "已选中",
    dry_run: "未收藏(dry-run)",
    favorited: "已加入收藏夹",
    already_favorited: "已在收藏夹",
    duplicate: "重复命中",
    favorite_failed: "收藏失败",
    not_processed: "未处理",
    search_failed: "搜索失败",
    no_result: "无结果",
    no_relevant: "无相关结果",
    pending: "等待搜索"
  };

  var STATUS_CATEGORIES = {
    favorited: "is-success",
    selected: "is-info",
    dry_run: "is-info",
    already_favorited: "is-info",
    duplicate: "is-neutral",
    not_processed: "is-neutral",
    no_relevant: "is-warn",
    no_result: "is-warn",
    favorite_failed: "is-danger",
    search_failed: "is-danger",
    pending: "is-neutral"
  };

  var WHITESPACE_PATTERN = /\s+/g;
  var BRACKET_PATTERN = /[\(（\[\【][^\)）\]\】]*[\)）\]\】]/g;
  var CJK_PATTERN = /[\u3400-\u9fff]/;
  var ARTIST_SPLIT_PATTERN = /[,，、/&]|\bfeat\.?\b|\bft\.?\b/i;

  // ===================== 错误类型 =====================
  function ApiError(message) { this.name = "ApiError"; this.message = message; }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  function RiskError(message) { this.name = "RiskError"; this.message = message; }
  RiskError.prototype = Object.create(Error.prototype);
  RiskError.prototype.constructor = RiskError;

  function NeteaseAuthError(message) { this.name = "NeteaseAuthError"; this.message = message; }
  NeteaseAuthError.prototype = Object.create(ApiError.prototype);
  NeteaseAuthError.prototype.constructor = NeteaseAuthError;

  function ValidationError(message) { this.name = "ValidationError"; this.message = message; }
  ValidationError.prototype = Object.create(Error.prototype);
  ValidationError.prototype.constructor = ValidationError;

  // ===================== 基础工具 =====================
  function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  function normalizeText(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/\u200e|\u200f|\ufeff/g, "")
      .replace(WHITESPACE_PATTERN, " ")
      .trim();
  }

  function htmlUnescape(value) {
    return String(value === null || value === undefined ? "" : value).replace(
      /&(#x[0-9a-fA-F]+|#[0-9]+|[a-zA-Z]+);/g,
      function (whole, code) {
        if (code.charAt(0) === "#") {
          var num = code.charAt(1).toLowerCase() === "x"
            ? parseInt(code.slice(2), 16)
            : parseInt(code.slice(1), 10);
          if (Number.isFinite(num) && num > 0) {
            try { return String.fromCodePoint(num); } catch (e) { return whole; }
          }
          return whole;
        }
        var map = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };
        return Object.prototype.hasOwnProperty.call(map, code) ? map[code] : whole;
      }
    );
  }

  function toInt(value) {
    if (typeof value === "boolean") return 0;
    if (typeof value === "number") return Number.isFinite(value) ? Math.max(Math.floor(value), 0) : 0;
    if (typeof value === "string") {
      var text = value.trim();
      if (/^\d+$/.test(text)) return parseInt(text, 10);
    }
    return 0;
  }

  function containsControlChars(text) {
    for (var i = 0; i < text.length; i++) {
      var code = text.charCodeAt(i);
      if (code < 32 || code === 127) return true;
    }
    return false;
  }

  function dedupeQueries(queries) {
    var seen = new Set();
    var result = [];
    for (var i = 0; i < queries.length; i++) {
      var query = queries[i];
      var key = keywordOf(query).toLowerCase();
      if (key && !seen.has(key)) {
        seen.add(key);
        result.push(query);
      }
    }
    return result;
  }

  function keywordOf(query) {
    var title = String(query.title || "");
    var artist = String(query.artist || "");
    return (title + (artist ? " " + artist : "")).trim().slice(0, MAX_KEYWORD_LENGTH);
  }

  function pad2(num) { return String(num).padStart(2, "0"); }

  function timestampText(date) {
    return String(date.getFullYear()) + pad2(date.getMonth() + 1) + pad2(date.getDate()) +
      "_" + pad2(date.getHours()) + pad2(date.getMinutes()) + pad2(date.getSeconds());
  }

  // ===================== MD5（用于 B 站 WBI 签名） =====================
  function md5(input) {
    function toUtf8Bytes(str) {
      var bytes = [];
      for (var i = 0; i < str.length; i++) {
        var code = str.charCodeAt(i);
        if (code < 0x80) {
          bytes.push(code);
        } else if (code < 0x800) {
          bytes.push(0xc0 | (code >> 6), 0x80 | (code & 0x3f));
        } else if (code >= 0xd800 && code <= 0xdbff && i + 1 < str.length) {
          var next = str.charCodeAt(++i);
          var cp = 0x10000 + ((code - 0xd800) << 10) + (next - 0xdc00);
          bytes.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
        } else {
          bytes.push(0xe0 | (code >> 12), 0x80 | ((code >> 6) & 0x3f), 0x80 | (code & 0x3f));
        }
      }
      return bytes;
    }

    var bytes = toUtf8Bytes(String(input));
    var bitLen = bytes.length * 8;
    bytes.push(0x80);
    while (bytes.length % 64 !== 56) bytes.push(0);
    var lo = bitLen >>> 0;
    var hi = Math.floor(bitLen / 0x100000000) >>> 0;
    bytes.push(lo & 0xff, (lo >>> 8) & 0xff, (lo >>> 16) & 0xff, (lo >>> 24) & 0xff);
    bytes.push(hi & 0xff, (hi >>> 8) & 0xff, (hi >>> 16) & 0xff, (hi >>> 24) & 0xff);

    var S = [
      7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22,
      5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20,
      4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23,
      6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21
    ];
    var K = [];
    for (var k = 0; k < 64; k++) {
      K[k] = Math.floor(Math.abs(Math.sin(k + 1)) * 0x100000000) >>> 0;
    }

    var a0 = 0x67452301;
    var b0 = 0xefcdab89;
    var c0 = 0x98badcfe;
    var d0 = 0x10325476;

    for (var offset = 0; offset < bytes.length; offset += 64) {
      var M = new Uint32Array(16);
      for (var j = 0; j < 16; j++) {
        M[j] = (bytes[offset + j * 4] | (bytes[offset + j * 4 + 1] << 8) |
          (bytes[offset + j * 4 + 2] << 16) | (bytes[offset + j * 4 + 3] << 24)) >>> 0;
      }
      var A = a0;
      var B = b0;
      var C = c0;
      var D = d0;
      for (var i = 0; i < 64; i++) {
        var F, g;
        if (i < 16) {
          F = (B & C) | (~B & D);
          g = i;
        } else if (i < 32) {
          F = (D & B) | (~D & C);
          g = (5 * i + 1) % 16;
        } else if (i < 48) {
          F = B ^ C ^ D;
          g = (3 * i + 5) % 16;
        } else {
          F = C ^ (B | ~D);
          g = (7 * i) % 16;
        }
        F = (F + A + K[i] + M[g]) >>> 0;
        A = D;
        D = C;
        C = B;
        B = (B + (((F << S[i]) | (F >>> (32 - S[i]))) >>> 0)) >>> 0;
      }
      a0 = (a0 + A) >>> 0;
      b0 = (b0 + B) >>> 0;
      c0 = (c0 + C) >>> 0;
      d0 = (d0 + D) >>> 0;
    }

    function leHex(num) {
      return [num & 0xff, (num >>> 8) & 0xff, (num >>> 16) & 0xff, (num >>> 24) & 0xff]
        .map(function (v) { return v.toString(16).padStart(2, "0"); })
        .join("");
    }
    return leHex(a0) + leHex(b0) + leHex(c0) + leHex(d0);
  }

  // ===================== B 站 WBI 签名 =====================
  function getWbiKeys(nav) {
    if (!nav || !nav.wbi_img || typeof nav.wbi_img !== "object") return null;
    var imgUrl = String(nav.wbi_img.img_url || "");
    var subUrl = String(nav.wbi_img.sub_url || "");
    var imgKey = imgUrl.split("/").pop().split(".")[0];
    var subKey = subUrl.split("/").pop().split(".")[0];
    if (!imgKey || !subKey) return null;
    return [imgKey, subKey];
  }

  function wbiQuery(params, wbiKeys, wtsOverride) {
    var origin = wbiKeys[0] + wbiKeys[1];
    var mixinKey = MIXIN_KEY_ENC_TAB.map(function (index) { return origin.charAt(index); }).join("").slice(0, 32);
    var signed = {};
    Object.keys(params || {}).forEach(function (key) {
      signed[key] = String(params[key]);
    });
    signed.wts = String(wtsOverride !== undefined ? wtsOverride : Math.floor(Date.now() / 1000));
    var filtered = {};
    Object.keys(signed).sort().forEach(function (key) {
      filtered[key] = String(signed[key]).replace(/[!'()*]/g, "");
    });
    function wbiEncode(value) {
      return encodeURIComponent(String(value)).replace(/%20/g, "+");
    }
    var query = Object.keys(filtered).map(function (key) {
      return wbiEncode(key) + "=" + wbiEncode(filtered[key]);
    }).join("&");
    var wRid = md5(query + mixinKey);
    return query + "&w_rid=" + wRid;
  }

  // ===================== 跨域请求封装（GM_xmlhttpRequest） =====================
  function gmRequest(options) {
    return new Promise(function (resolve, reject) {
      if (typeof GM_xmlhttpRequest === "function") {
        try {
          GM_xmlhttpRequest({
            method: options.method || "GET",
            url: options.url,
            headers: options.headers || {},
            data: options.data,
            anonymous: false,
            timeout: options.timeout || 30000,
            onload: function (res) {
              resolve({
                status: res.status,
                text: res.responseText || "",
                finalUrl: res.finalUrl || res.responseURL || options.url
              });
            },
            onerror: function () {
              reject(new ApiError("无法连接：" + options.url));
            },
            ontimeout: function () {
              reject(new ApiError("请求超时：" + options.url));
            },
            onabort: function () {
              reject(new ApiError("请求已取消：" + options.url));
            }
          });
        } catch (err) {
          reject(new ApiError("跨域请求失败：" + (err && err.message ? err.message : String(err))));
        }
        return;
      }
      if (typeof fetch === "function") {
        var init = {
          method: options.method || "GET",
          headers: options.headers || {},
          redirect: "follow"
        };
        if (options.data !== undefined) init.body = options.data;
        fetch(options.url, init).then(function (response) {
          return response.text().then(function (text) {
            resolve({ status: response.status, text: text, finalUrl: response.url });
          });
        }).catch(function (err) {
          reject(new ApiError("无法连接：" + options.url + "（" + (err && err.message ? err.message : String(err)) + "）"));
        });
        return;
      }
      reject(new ApiError("当前环境不支持跨域请求，请通过 Tampermonkey 安装本脚本"));
    });
  }

  // ===================== B 站接口 =====================
  function encodeForm(obj) {
    return Object.keys(obj).map(function (key) {
      return encodeURIComponent(key) + "=" + encodeURIComponent(String(obj[key]));
    }).join("&");
  }

  async function fetchJson(url, options) {
    var opts = Object.assign({ credentials: "include", cache: "no-store" }, options || {});
    var response;
    try {
      response = await fetch(url, opts);
    } catch (err) {
      throw new ApiError("无法连接 B 站接口");
    }
    if (response.status === 412) throw new RiskError("接口返回 HTTP 412，触发风控，请稍后再试或增大间隔");
    if (response.status === 403) throw new RiskError("接口返回 HTTP 403，可能触发风控");
    if (!response.ok) throw new ApiError("接口返回 HTTP " + response.status);
    try {
      var payload = await response.json();
      if (!payload || typeof payload !== "object") throw new Error("bad payload");
      return payload;
    } catch (err) {
      throw new ApiError("接口返回非 JSON");
    }
  }

  function expectBiliOk(payload, action) {
    if (!payload || typeof payload !== "object") throw new ApiError(action + "失败：接口返回格式异常");
    if (payload.code !== 0) {
      throw new ApiError((action + "失败：code=" + payload.code + " " + String(payload.message || "").trim()).trim());
    }
    return payload;
  }

  async function biliGet(url, action) {
    var payload = await fetchJson(url);
    return expectBiliOk(payload, action);
  }

  async function biliPostForm(url, form, action) {
    var payload = await fetchJson(url, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: encodeForm(form)
    });
    return expectBiliOk(payload, action);
  }

  async function fetchNav() {
    var payload = await fetchJson(NAV_API);
    if (payload.code === -101) {
      var fallback = payload.data && typeof payload.data === "object" ? payload.data : {};
      fallback.isLogin = false;
      return fallback;
    }
    if (payload.code !== 0) {
      throw new ApiError(("获取登录状态失败：code=" + payload.code + " " + String(payload.message || "")).trim());
    }
    var data = payload.data && typeof payload.data === "object" ? payload.data : {};
    data.isLogin = Boolean(data.isLogin);
    return data;
  }

  function getCookie(name) {
    var parts = String(document.cookie || "").split(";");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i];
      var eq = part.indexOf("=");
      if (eq > 0 && part.slice(0, eq).trim() === name) {
        try { return decodeURIComponent(part.slice(eq + 1).trim()); } catch (e) { return part.slice(eq + 1).trim(); }
      }
    }
    return "";
  }

  // ===================== 搜索 =====================
  async function requestSearchJson(url) {
    var response;
    try {
      response = await fetch(url, { credentials: "include", cache: "no-store" });
    } catch (err) {
      return { payload: null, error: "搜索请求失败：无法连接 B 站接口" };
    }
    if (response.status === 412) throw new RiskError("搜索接口返回 HTTP 412，触发风控，请稍后再试或增大间隔");
    if (response.status === 403) throw new RiskError("搜索接口返回 HTTP 403，可能触发风控");
    if (response.status !== 200) return { payload: null, error: "搜索接口返回 HTTP " + response.status };
    try {
      var payload = await response.json();
      if (!payload || typeof payload !== "object") return { payload: null, error: "搜索接口返回格式异常" };
      return { payload: payload, error: null };
    } catch (err) {
      return { payload: null, error: "搜索接口返回非 JSON" };
    }
  }

  function parseSearchPayload(payload) {
    var code = payload.code;
    if (code === -412 || code === -352) {
      throw new RiskError("搜索接口触发风控（code=" + code + "），请稍后再试或增大间隔");
    }
    if (code !== 0) {
      return { items: null, error: ("搜索接口错误：code=" + code + " " + String(payload.message || "")).trim() };
    }
    var data = payload.data;
    if (data && typeof data === "object" && Array.isArray(data.result)) {
      return { items: data.result.filter(function (item) { return item && typeof item === "object" && !Array.isArray(item); }) };
    }
    if (data && typeof data === "object" && data.v_voucher) {
      return { items: null, error: "搜索接口要求风控校验（v_voucher）" };
    }
    return { items: [] };
  }

  async function fetchSearchPage(keyword, pageNo, wbiKeys) {
    var params = {
      search_type: "video",
      keyword: keyword,
      page: pageNo,
      page_size: SEARCH_PAGE_SIZE,
      order: "totalrank",
      platform: "pc",
      web_location: "1430654"
    };
    var errors = [];
    var plainUrl = SEARCH_API_PLAIN + "?" + encodeParams(params);
    var result = await requestSearchJson(plainUrl);
    if (result.error) {
      errors.push(result.error);
    } else if (result.payload) {
      var parsed = parseSearchPayload(result.payload);
      if (parsed.items !== null) return { items: parsed.items, error: null };
      if (parsed.error) errors.push(parsed.error);
    }
    if (wbiKeys) {
      var wbiUrl = SEARCH_API_WBI + "?" + wbiQuery(params, wbiKeys);
      var wbiResult = await requestSearchJson(wbiUrl);
      if (wbiResult.error) {
        errors.push(wbiResult.error);
      } else if (wbiResult.payload) {
        var wbiParsed = parseSearchPayload(wbiResult.payload);
        if (wbiParsed.items !== null) return { items: wbiParsed.items, error: null };
        if (wbiParsed.error) errors.push(wbiParsed.error);
      }
    }
    var uniqueErrors = [];
    errors.forEach(function (item) { if (item && uniqueErrors.indexOf(item) === -1) uniqueErrors.push(item); });
    return { items: [], error: uniqueErrors.length ? uniqueErrors.join("；") : "搜索接口无有效响应" };
  }

  function encodeParams(params) {
    return Object.keys(params).map(function (key) {
      return encodeURIComponent(key) + "=" + encodeURIComponent(String(params[key]));
    }).join("&");
  }

  function parseVideo(raw, keyword) {
    if (!raw || raw.type !== "video") return null;
    var aid = toInt(raw.aid) || toInt(raw.id);
    if (aid <= 0) return null;
    var title = htmlUnescape(String(raw.title || "").replace(/<[^>]+>/g, "")).trim();
    if (!title) return null;
    var bvid = String(raw.bvid || "").trim();
    var url = "https://www.bilibili.com/video/" + (bvid || ("av" + aid));
    return {
      keyword: keyword,
      aid: aid,
      bvid: bvid,
      title: title,
      author: String(raw.author || "").trim(),
      favorites: toInt(raw.favorites),
      play: toInt(raw.play),
      url: url
    };
  }

  // ===================== 标题匹配 =====================
  function normalizeMatchText(text) {
    var normalized = String(text === null || text === undefined ? "" : text).normalize("NFKC").toLowerCase();
    var pieces = "";
    for (var i = 0; i < normalized.length; i++) {
      var ch = normalized[i];
      pieces += /[\p{L}\p{N}]/u.test(ch) ? ch : " ";
    }
    return pieces.replace(WHITESPACE_PATTERN, " ").trim();
  }

  function songCoreTitle(title) {
    var stripped = String(title || "").replace(BRACKET_PATTERN, " ");
    var core = normalizeMatchText(stripped);
    return core || normalizeMatchText(title);
  }

  function artistTokens(artist) {
    var tokens = [];
    String(artist || "").split(ARTIST_SPLIT_PATTERN).forEach(function (part) {
      var norm = normalizeMatchText(part);
      if (!norm || norm.replace(/ /g, "").length < 2) return;
      if (tokens.indexOf(norm) === -1) tokens.push(norm);
    });
    return tokens;
  }

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function phraseInTitle(phraseNorm, titleNorm) {
    if (!phraseNorm || !titleNorm) return false;
    if (CJK_PATTERN.test(phraseNorm)) {
      var titleCompact = titleNorm.replace(/ /g, "");
      var tokens = phraseNorm.split(" ").filter(Boolean);
      if (tokens.length <= 1) return titleCompact.indexOf(phraseNorm.replace(/ /g, "")) !== -1;
      return tokens.every(function (token) { return titleCompact.indexOf(token) !== -1; });
    }
    var pattern = new RegExp("(?<![0-9a-z])" + escapeRegExp(phraseNorm) + "(?![0-9a-z])");
    return pattern.test(titleNorm);
  }

  function relevanceLevel(videoTitle, coreTitle, tokens) {
    var titleNorm = normalizeMatchText(videoTitle);
    if (!titleNorm) return 0;
    var coreCompact = coreTitle.replace(/ /g, "");
    var artistMatched = tokens.some(function (token) { return phraseInTitle(token, titleNorm); });
    if (coreCompact.length < 2) return artistMatched ? 2 : 0;
    if (!phraseInTitle(coreTitle, titleNorm)) return 0;
    return artistMatched ? 2 : 1;
  }

  function selectBestVideo(candidates, query, priorityKeywords) {
    var coreTitle = songCoreTitle(query.title || "");
    var tokens = artistTokens(query.artist || "");
    var scored = candidates.map(function (video) {
      return { video: video, level: relevanceLevel(video.title, coreTitle, tokens) };
    });
    var matched = scored.filter(function (item) { return item.level >= 1; });
    if (!matched.length) {
      return {
        video: null,
        candidateCount: 0,
        note: "共 " + candidates.length + " 条候选，标题均未匹配歌名《" + String(query.title || "") + "》，已跳过"
      };
    }

    var priorityPairs = [];
    (priorityKeywords || []).forEach(function (term) {
      var compact = normalizeMatchText(term).replace(/ /g, "");
      if (compact) priorityPairs.push({ term: term, compact: compact });
    });
    var sentinel = priorityPairs.length;

    function priorityRank(video) {
      var titleCompact = normalizeMatchText(video.title).replace(/ /g, "");
      for (var i = 0; i < priorityPairs.length; i++) {
        if (titleCompact.indexOf(priorityPairs[i].compact) !== -1) return i;
      }
      return sentinel;
    }

    var ranked = matched.map(function (item) {
      return { rank: priorityRank(item.video), video: item.video, level: item.level };
    });
    var bestRank = ranked[0].rank;
    ranked.forEach(function (item) { if (item.rank < bestRank) bestRank = item.rank; });
    var pool = ranked.filter(function (item) { return item.rank === bestRank; });

    function isBetter(candidate, current) {
      if (candidate.level !== current.level) return candidate.level > current.level;
      if (candidate.video.favorites !== current.video.favorites) return candidate.video.favorites > current.video.favorites;
      if (candidate.video.play !== current.video.play) return candidate.video.play > current.video.play;
      return candidate.video.aid > current.video.aid;
    }

    var best = pool[0];
    for (var i = 1; i < pool.length; i++) {
      if (isBetter(pool[i], best)) best = pool[i];
    }

    var notes = [];
    if (priorityPairs.length) {
      if (bestRank < sentinel) notes.push("优先词命中「" + priorityPairs[bestRank].term + "」");
      else notes.push("未命中优先词，按歌手匹配与收藏量选择");
    }
    if (best.level < 2 && query.artist) notes.push("标题未匹配到歌手");
    if (matched.length < candidates.length) {
      notes.push("共 " + candidates.length + " 条候选，标题匹配 " + matched.length + " 条");
    }
    if (bestRank < sentinel && pool.length < matched.length) {
      notes.push("同优先词候选 " + pool.length + " 条");
    }
    return { video: best.video, candidateCount: pool.length, note: notes.join("；") };
  }

  function makeRow(keyword, songTitle, songArtist, video, candidateCount, status, message) {
    return {
      keyword: keyword,
      song_title: songTitle,
      song_artist: songArtist,
      video: video,
      candidate_count: candidateCount,
      status: status,
      message: message || ""
    };
  }

  async function searchKeyword(query, pagesPerKeyword, searchDelayMs, wbiKeys, priorityKeywords) {
    var keyword = keywordOf(query);
    try {
      var videos = new Map();
      var lastError = null;
      for (var pageNo = 1; pageNo <= pagesPerKeyword; pageNo++) {
        var result = await fetchSearchPage(keyword, pageNo, wbiKeys);
        if (result.error && (!result.items || !result.items.length)) {
          await sleep(searchDelayMs);
          result = await fetchSearchPage(keyword, pageNo, wbiKeys);
        }
        if (result.error && (!result.items || !result.items.length)) {
          lastError = result.error;
          break;
        }
        var items = result.items || [];
        var added = 0;
        for (var i = 0; i < items.length; i++) {
          var video = parseVideo(items[i], keyword);
          if (video && !videos.has(video.aid)) {
            videos.set(video.aid, video);
            added++;
          }
        }
        if (!items.length || (pageNo > 1 && added === 0)) break;
        if (pageNo < pagesPerKeyword) await sleep(searchDelayMs);
      }
      if (!videos.size) {
        if (lastError) return makeRow(keyword, query.title, query.artist || "", null, 0, "search_failed", lastError);
        return makeRow(keyword, query.title, query.artist || "", null, 0, "no_result", "未找到视频");
      }
      var picked = selectBestVideo(Array.from(videos.values()), query, priorityKeywords);
      if (!picked.video) return makeRow(keyword, query.title, query.artist || "", null, 0, "no_relevant", picked.note);
      var note = picked.note;
      if (lastError) note = note ? note + "；" + lastError : lastError;
      return makeRow(keyword, query.title, query.artist || "", picked.video, picked.candidateCount, "selected", note);
    } catch (err) {
      if (err instanceof RiskError) {
        return makeRow(keyword, query.title, query.artist || "", null, 0, "search_failed", err.message);
      }
      return makeRow(keyword, query.title, query.artist || "", null, 0, "search_failed",
        "搜索异常：" + (err && err.message ? err.message : String(err)));
    }
  }

  async function searchAll(songs, pages, wbiKeys, priorityKeywords, onProgress) {
    var results = new Array(songs.length);
    var next = 0;
    var completed = 0;
    async function worker() {
      while (true) {
        var index = next++;
        if (index >= songs.length) return;
        var row = await searchKeyword(songs[index], pages, SEARCH_PAGE_DELAY_MS, wbiKeys, priorityKeywords);
        results[index] = row;
        completed++;
        if (onProgress) onProgress(completed, songs.length, index, row);
      }
    }
    var workers = [];
    var workerCount = Math.min(SEARCH_CONCURRENCY, songs.length);
    for (var i = 0; i < workerCount; i++) workers.push(worker());
    await Promise.all(workers);
    return results;
  }

  function markDuplicateRows(rows) {
    var seen = new Set();
    rows.forEach(function (row) {
      if (!row || !row.video) return;
      if (seen.has(row.video.aid)) {
        row.status = "duplicate";
        row.message = "与前面歌曲选中的视频相同，仅首个执行收藏";
      } else {
        seen.add(row.video.aid);
      }
    });
  }

  // ===================== 收藏夹接口 =====================
  async function listFolders(mid) {
    var payload = await biliGet(FOLDER_LIST_API.replace("{mid}", String(mid)), "获取收藏夹列表");
    var data = payload.data;
    var folders = data && Array.isArray(data.list) ? data.list : [];
    var result = [];
    folders.forEach(function (folder) {
      if (!folder || typeof folder !== "object") return;
      if (typeof folder.id === "number" && folder.id > 0 && typeof folder.title === "string" && folder.title) {
        result.push(folder);
      }
    });
    return result;
  }

  async function createFolder(csrf, name) {
    var payload = await biliPostForm(FOLDER_ADD_API, { title: name, privacy: "0", csrf: csrf }, "新建收藏夹");
    var data = payload.data;
    var folderId = data && typeof data.id === "number" ? data.id : 0;
    if (!(folderId > 0)) throw new ApiError("新建收藏夹失败：接口未返回有效收藏夹 ID");
    return folderId;
  }

  async function fetchExistingIds(mediaId) {
    var payload = await biliGet(FAV_IDS_API.replace("{media_id}", String(mediaId)), "获取收藏夹内容");
    var data = payload.data;
    var ids = new Set();
    if (Array.isArray(data)) {
      data.forEach(function (item) {
        if (item && typeof item === "object") {
          var itemType = item.type === undefined ? 2 : item.type;
          if (itemType === 2 && typeof item.id === "number" && item.id > 0) ids.add(item.id);
        } else if (typeof item === "number" && item > 0) {
          ids.add(item);
        }
      });
    }
    return ids;
  }

  async function favoriteOne(csrf, folderId, video) {
    var form = {
      rid: String(video.aid),
      type: "2",
      add_media_ids: String(folderId),
      del_media_ids: "",
      csrf: csrf
    };
    var response;
    try {
      response = await fetch(FAV_DEAL_API, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: encodeForm(form)
      });
    } catch (err) {
      return { status: "favorite_failed", message: "收藏请求失败：无法连接 B 站接口" };
    }
    if (response.status === 412) throw new RiskError("收藏接口返回 HTTP 412，触发风控");
    if (response.status !== 200) return { status: "favorite_failed", message: "收藏失败：HTTP " + response.status };
    var payload;
    try {
      payload = await response.json();
    } catch (err) {
      return { status: "favorite_failed", message: "收藏失败：接口返回非 JSON" };
    }
    if (!payload || typeof payload !== "object") return { status: "favorite_failed", message: "收藏失败：接口返回格式异常" };
    var code = payload.code;
    var message = String(payload.message || "").trim();
    if (code === 0) return { status: "favorited", message: "" };
    if (code === 11010) return { status: "already_favorited", message: "B 站提示该视频已收藏，已跳过" };
    return { status: "favorite_failed", message: ("收藏失败：code=" + code + " " + message).trim() };
  }

  // ===================== 歌单链接解析 =====================
  function parsePlaylistUrl(value) {
    try {
      var url = new URL(String(value || "").trim());
      if (url.protocol !== "https:") return null;
      return url;
    } catch (err) {
      return null;
    }
  }

  function isAppleUrl(value) {
    var url = parsePlaylistUrl(value);
    return Boolean(url && APPLE_PLAYLIST_HOSTS.indexOf(url.hostname.toLowerCase()) !== -1);
  }

  function isNeteaseUrl(value) {
    var url = parsePlaylistUrl(value);
    return Boolean(url && NETEASE_PLAYLIST_HOSTS.indexOf(url.hostname.toLowerCase()) !== -1);
  }

  function isPlaylistUrl(value) {
    return isAppleUrl(value) || isNeteaseUrl(value);
  }

  function extractNeteaseId(value) {
    var url = parsePlaylistUrl(value);
    if (!url || NETEASE_PLAYLIST_HOSTS.indexOf(url.hostname.toLowerCase()) === -1) return null;
    var candidates = [];
    try {
      var id = url.searchParams.get("id");
      if (id) candidates.push(id);
    } catch (err) { /* ignore */ }
    if (url.hash && url.hash.indexOf("?") !== -1) {
      try {
        var hashId = new URLSearchParams(url.hash.slice(url.hash.indexOf("?") + 1)).get("id");
        if (hashId) candidates.push(hashId);
      } catch (err) { /* ignore */ }
    }
    for (var i = 0; i < candidates.length; i++) {
      var cleaned = String(candidates[i]).trim();
      if (/^\d{5,}$/.test(cleaned)) return cleaned;
    }
    return null;
  }

  function parseApplePlaylistHtml(pageHtml) {
    var match = String(pageHtml || "").match(/<script[^>]*\bid=["']serialized-server-data["'][^>]*>([\s\S]*?)<\/script>/i);
    if (!match) throw new ApiError("未能从 Apple Music 页面解析歌单数据，请确认链接是公开歌单");
    var data;
    try {
      data = JSON.parse(match[1]);
    } catch (err) {
      throw new ApiError("Apple Music 歌单数据格式异常");
    }
    var entries = data && Array.isArray(data.data) ? data.data : null;
    if (!entries) throw new ApiError("Apple Music 歌单数据结构异常");

    var pageTitle = "";
    var titleMatch = String(pageHtml || "").match(/<title[^>]*>([\s\S]*?)<\/title>/i);
    if (titleMatch) pageTitle = normalizeText(htmlUnescape(titleMatch[1].replace(/<[^>]+>/g, "")));

    var playlistName = "";
    var songs = [];
    entries.forEach(function (entry) {
      var pageData = entry && typeof entry === "object" ? entry.data : null;
      var sections = pageData && typeof pageData === "object" ? pageData.sections : null;
      if (!Array.isArray(sections)) return;
      sections.forEach(function (section) {
        var items = section && typeof section === "object" ? section.items : null;
        if (!Array.isArray(items)) return;
        items.forEach(function (item) {
          if (!item || typeof item !== "object") return;
          var itemId = String(item.id || "");
          if (itemId.indexOf("playlist-detail-header") === 0) {
            if (!playlistName && typeof item.title === "string" && item.title.trim()) {
              playlistName = normalizeText(htmlUnescape(item.title));
            }
            return;
          }
          var descriptor = item.contentDescriptor;
          var kind = descriptor && typeof descriptor === "object" ? descriptor.kind : null;
          if (kind !== "song" && itemId.indexOf("track-lockup") !== 0) return;
          if (typeof item.title !== "string") return;
          var title = normalizeText(htmlUnescape(item.title));
          if (!title) return;
          var artist = "";
          if (typeof item.artistName === "string" && item.artistName.trim()) {
            artist = normalizeText(htmlUnescape(item.artistName));
          } else if (Array.isArray(item.subtitleLinks)) {
            var names = [];
            item.subtitleLinks.forEach(function (link) {
              if (link && typeof link === "object" && typeof link.title === "string") {
                var name = normalizeText(htmlUnescape(link.title));
                if (name && names.indexOf(name) === -1) names.push(name);
              }
            });
            artist = names.join(", ");
          }
          songs.push({ title: title.slice(0, MAX_KEYWORD_LENGTH), artist: artist.slice(0, MAX_KEYWORD_LENGTH) });
        });
      });
    });

    return { name: playlistName || pageTitle || "Apple Music 歌单", songs: dedupeQueries(songs) };
  }

  async function loadApplePlaylist(url) {
    if (!isAppleUrl(url)) throw new ApiError("仅支持 https://music.apple.com 的 Apple Music 歌单链接");
    var res;
    try {
      res = await gmRequest({ url: url, headers: { "Accept-Language": "zh-CN,zh;q=0.9" }, timeout: 40000 });
    } catch (err) {
      throw new ApiError("打开 Apple Music 歌单失败：" + (err && err.message ? err.message : "无法连接"));
    }
    if (res.status !== 200) throw new ApiError("打开 Apple Music 歌单失败：HTTP " + res.status);
    var parsed = parseApplePlaylistHtml(res.text);
    if (!parsed.songs.length) throw new ApiError("该歌单中未解析到歌曲，请确认歌单为公开歌单");
    return parsed;
  }

  async function neteaseGetJson(url, action) {
    var res;
    try {
      res = await gmRequest({
        url: url,
        headers: { "Accept": "application/json, text/plain, */*", "Accept-Language": "zh-CN,zh;q=0.9" },
        timeout: NETEASE_TIMEOUT_MS
      });
    } catch (err) {
      throw new ApiError(action + "失败：" + (err && err.message ? err.message : "无法连接"));
    }
    if (res.status !== 200) throw new ApiError(action + "失败：HTTP " + res.status);
    var payload;
    try {
      payload = JSON.parse(res.text);
    } catch (err) {
      throw new ApiError(action + "失败：接口返回非 JSON");
    }
    if (!payload || typeof payload !== "object") throw new ApiError(action + "失败：接口返回格式异常");
    return payload;
  }

  async function fetchNeteaseAccount() {
    try {
      var payload = await neteaseGetJson(NETEASE_ACCOUNT_API, "读取网易云登录状态");
      if (payload.code !== 200 || !payload.profile || typeof payload.profile !== "object") return null;
      return payload.profile;
    } catch (err) {
      return null;
    }
  }

  function normalizeNeteaseTracks(tracks, maxCount) {
    var songs = [];
    var list = Array.isArray(tracks) ? tracks.slice(0, maxCount || MAX_SONGS) : [];
    list.forEach(function (track) {
      if (!track || typeof track !== "object") return;
      if (typeof track.name !== "string") return;
      var title = normalizeText(htmlUnescape(track.name));
      if (!title) return;
      var artist = "";
      if (Array.isArray(track.ar)) {
        var names = [];
        track.ar.forEach(function (item) {
          if (item && typeof item === "object" && typeof item.name === "string") {
            var name = normalizeText(htmlUnescape(item.name));
            if (name && names.indexOf(name) === -1) names.push(name);
          }
        });
        artist = names.join(", ");
      }
      songs.push({ title: title.slice(0, MAX_KEYWORD_LENGTH), artist: artist.slice(0, MAX_KEYWORD_LENGTH) });
    });
    return dedupeQueries(songs);
  }

  async function loadNeteasePlaylist(url) {
    if (!isNeteaseUrl(url)) throw new ApiError("仅支持网易云音乐的歌单链接（music.163.com 或 163cn.tv）");
    var playlistId = extractNeteaseId(url);
    if (!playlistId) {
      var res;
      try {
        res = await gmRequest({ url: url, headers: { "Accept-Language": "zh-CN,zh;q=0.9" }, timeout: NETEASE_TIMEOUT_MS });
      } catch (err) {
        throw new ApiError("解析网易云短链失败：" + (err && err.message ? err.message : "无法连接"));
      }
      if (res.status !== 200) throw new ApiError("解析网易云短链失败：HTTP " + res.status);
      var finalUrl = res.finalUrl || "";
      playlistId = extractNeteaseId(finalUrl);
      if (!playlistId) {
        var patterns = [/playlist[?][^"'\s<>]*\bid=(\d{5,})/, /playlist\/(\d{5,})/];
        for (var p = 0; p < patterns.length; p++) {
          var match = String(res.text || "").match(patterns[p]) || finalUrl.match(patterns[p]);
          if (match) { playlistId = match[1]; break; }
        }
      }
      if (!playlistId) throw new ApiError("无法从网易云链接中解析歌单 ID，请确认是歌单分享链接");
    }

    var playlistName = "";
    var trackCount = null;
    var tracks = [];
    var seen = new Set();
    for (var attempt = 0; attempt < 5; attempt++) {
      var apiUrl = NETEASE_PLAYLIST_API + "?id=" + encodeURIComponent(playlistId) + "&n=1000&s=" + tracks.length;
      var payload = await neteaseGetJson(apiUrl, "读取网易云歌单");
      var code = payload.code;
      if (code !== 200) {
        var message = String(payload.message || payload.msg || "").trim();
        if (code === 401 || code === 20001 || code === 301) {
          throw new NeteaseAuthError("该网易云歌单需要登录网易云音乐后才能读取（" + (message || "未登录") + "）");
        }
        throw new ApiError(("读取网易云歌单失败：code=" + code + " " + message).trim());
      }
      var playlist = payload.playlist;
      if (!playlist || typeof playlist !== "object") throw new ApiError("网易云歌单数据结构异常");
      if (!playlistName) {
        if (typeof playlist.name === "string" && playlist.name.trim()) playlistName = normalizeText(playlist.name);
        if (typeof playlist.trackCount === "number" && playlist.trackCount >= 0) trackCount = Math.floor(playlist.trackCount);
      }
      var rawTracks = Array.isArray(playlist.tracks) ? playlist.tracks : [];
      if (!rawTracks.length) break;
      var added = 0;
      rawTracks.forEach(function (track) {
        if (!track || typeof track !== "object") return;
        if (track.id !== undefined && track.id !== null) {
          if (seen.has(track.id)) return;
          seen.add(track.id);
        }
        tracks.push(track);
        added++;
      });
      if (!added) break;
      if (trackCount !== null && tracks.length >= trackCount) break;
      if (tracks.length >= MAX_SONGS) break;
    }

    if (trackCount !== null && trackCount > 10 && tracks.length <= 10) {
      throw new NeteaseAuthError("未能完整读取网易云歌单（仅获取到前 10 首），需要登录网易云音乐后才能完整读取");
    }

    var songs = normalizeNeteaseTracks(tracks, MAX_SONGS);
    if (!songs.length) throw new ApiError("该网易云歌单中未解析到歌曲，请确认歌单内容");
    return { name: playlistName || "网易云歌单", songs: songs, trackCount: trackCount };
  }

  async function loadPlaylist(url) {
    if (isAppleUrl(url)) return loadApplePlaylist(url);
    if (isNeteaseUrl(url)) return loadNeteasePlaylist(url);
    throw new ApiError("仅支持 Apple Music（https://music.apple.com/...）或网易云音乐（https://music.163.com/...、https://163cn.tv/...）的歌单链接");
  }

  // ===================== CSV 导出 =====================
  function csvSafe(value) {
    var text = value === null || value === undefined ? "" : String(value);
    if (text && "=+-@\t\r".indexOf(text[0]) !== -1) return "'" + text;
    return text;
  }

  function csvCell(value) {
    var text = value === null || value === undefined ? "" : String(value);
    if (/[",\r\n]/.test(text)) return '"' + text.replace(/"/g, '""') + '"';
    return text;
  }

  function buildCsv(rows) {
    var lines = [];
    var header = ["歌曲", "歌手", "搜索关键词", "状态", "视频标题", "UP主", "收藏量", "播放量", "aid", "BV号", "链接", "说明"];
    lines.push(header.map(csvCell).join(","));
    (rows || []).forEach(function (row) {
      var video = row.video;
      var fields = [
        csvSafe(row.song_title),
        csvSafe(row.song_artist),
        csvSafe(row.keyword),
        csvSafe(STATUS_LABELS[row.status] || row.status),
        csvSafe(video ? video.title : ""),
        csvSafe(video ? video.author : ""),
        video ? video.favorites : "",
        video ? video.play : "",
        video ? video.aid : "",
        csvSafe(video ? video.bvid : ""),
        video ? video.url : "",
        csvSafe(row.message)
      ];
      lines.push(fields.map(csvCell).join(","));
    });
    return lines.join("\r\n") + "\r\n";
  }

  // ===================== 界面 =====================
  var el = {};
  var state = {
    statusLoading: false,
    starting: false,
    jobRunning: false,
    biliLogin: false,
    uname: "",
    nav: null,
    neteaseLogin: false,
    neteaseName: "",
    folders: [],
    foldersLoading: false,
    rowEls: new Map(),
    currentRows: [],
    lastRows: null
  };

  var STYLE_TEXT = `
:host { all: initial; }
* { box-sizing: border-box; }
.launcher {
  position: fixed; right: 24px; bottom: 24px; z-index: 2147483000;
  display: inline-flex; align-items: center; gap: 8px;
  padding: 10px 16px; border: none; border-radius: 999px;
  background: linear-gradient(135deg, #ff8fb0 0%, #e94b7d 55%, #d63869 100%);
  color: #fff; font: 700 14px/1.2 system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  cursor: pointer; box-shadow: 0 10px 24px -8px rgba(233, 75, 125, 0.72);
}
.launcher:hover { filter: brightness(1.05); }
.launcher.is-open { background: #2b2f36; box-shadow: 0 10px 24px -10px rgba(0, 0, 0, 0.5); }
.panel {
  position: fixed; right: 24px; bottom: 82px; z-index: 2147483001;
  width: min(760px, calc(100vw - 24px)); max-height: min(86vh, 900px);
  display: flex; flex-direction: column;
  background: #fbfaf7; color: #1f2328; border: 1px solid #e7e2da; border-radius: 18px;
  box-shadow: 0 28px 70px -20px rgba(25, 25, 35, 0.45);
  font: 13px/1.55 system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif;
  overflow: hidden;
}
.panel[hidden] { display: none; }
.panel-head {
  display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
  padding: 16px 18px 12px; background: #fff; border-bottom: 1px solid #f0ece7;
}
.panel-title { font-size: 17px; font-weight: 800; letter-spacing: -0.01em; }
.panel-title .ver {
  display: inline-block; margin-left: 6px; padding: 2px 8px; border-radius: 999px;
  background: #fdeef3; color: #d63869; font-size: 11px; font-weight: 700; vertical-align: 2px;
}
.panel-sub { margin-top: 3px; color: #6b7280; font-size: 12px; }
.icon-btn {
  flex: none; width: 30px; height: 30px; border: 1px solid #e7e2da; border-radius: 10px;
  background: #fff; color: #6b7280; font-size: 20px; line-height: 1; cursor: pointer;
}
.icon-btn:hover { background: #f6f4f0; }
.status-row {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 10px 18px; background: #fff; border-bottom: 1px solid #f0ece7;
}
.pill {
  display: inline-flex; align-items: center; gap: 7px; max-width: 100%;
  padding: 6px 12px; border: 1px solid #e7e2da; border-radius: 999px;
  background: #fff; color: #4b5563; font: 600 12.5px/1.3 inherit; cursor: pointer;
}
.pill .dot { width: 8px; height: 8px; flex: none; border-radius: 50%; background: #b8b2aa; }
.pill[data-state="ok"] { color: #1f7a4c; border-color: #c8e7d4; background: #f3fbf6; }
.pill[data-state="ok"] .dot { background: #2fa564; }
.pill[data-state="warn"] { color: #9a6412; border-color: #f0d9b1; background: #fdf6ea; }
.pill[data-state="warn"] .dot { background: #e09a2c; }
.pill[data-state="error"] { color: #b42318; border-color: #f2c9c4; background: #fdf2f0; }
.pill[data-state="error"] .dot { background: #d92d20; }
.pill[data-state="loading"] .dot { background: #e94b7d; animation: bf-pulse 1.1s ease-in-out infinite; }
@keyframes bf-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.35; transform: scale(0.7); } }
.ghost-btn {
  padding: 6px 12px; border: 1px solid #e7e2da; border-radius: 10px;
  background: #fff; color: #374151; font: 600 12.5px/1.3 inherit; cursor: pointer; white-space: nowrap;
}
.ghost-btn:hover { background: #f6f4f0; }
.ghost-btn:disabled { opacity: 0.55; cursor: default; }
.notice {
  margin: 10px 18px 0; padding: 9px 12px; border-radius: 10px; font-size: 12.5px; line-height: 1.6;
  border: 1px solid #f2c9c4; background: #fdf2f0; color: #b42318; overflow-wrap: anywhere;
}
.notice[hidden] { display: none; }
.notice[data-kind="info"] { border-color: #cfe0f5; background: #f1f7fd; color: #1d4f8f; }
.notice[data-kind="warn"] { border-color: #f0d9b1; background: #fdf6ea; color: #9a6412; }
.panel-body { padding: 14px 18px 18px; overflow: auto; }
.group { border: none; margin: 0 0 12px; padding: 0; }
.group-title, legend { display: block; padding: 0; margin: 0 0 6px; font-size: 12.5px; font-weight: 700; color: #374151; }
.segmented {
  display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 3px;
  border: 1px solid #e7e2da; border-radius: 12px; background: #f6f4f0;
}
.segmented label { cursor: pointer; }
.segmented input { position: absolute; opacity: 0; pointer-events: none; }
.segmented span {
  display: block; padding: 6px 12px; border-radius: 9px; color: #4b5563; font-size: 12.5px; font-weight: 600; white-space: nowrap;
}
.segmented input:checked + span { background: #fff; color: #d63869; box-shadow: 0 1px 4px rgba(25, 25, 35, 0.12); }
label { font-size: 12.5px; font-weight: 600; color: #374151; }
input[type="url"], input[type="text"], input[type="number"], textarea, select {
  width: 100%; margin-top: 5px; padding: 8px 10px;
  border: 1px solid #ddd6cb; border-radius: 10px; background: #fff;
  color: #1f2328; font: 13px/1.5 inherit;
}
textarea { resize: vertical; min-height: 84px; }
input:focus, textarea:focus, select:focus { outline: 2px solid rgba(233, 75, 125, 0.28); border-color: #e94b7d; }
input[aria-invalid="true"], textarea[aria-invalid="true"], select[aria-invalid="true"] { border-color: #d92d20; }
.hint { margin: 5px 0 0; color: #8a8f98; font-size: 11.5px; line-height: 1.6; }
.hint.center { text-align: center; }
.source-panel { margin-bottom: 12px; }
.grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 10px; }
.checkline { display: flex; align-items: flex-start; gap: 8px; margin: 8px 0 12px; cursor: pointer; font-weight: 600; }
.checkline input { margin-top: 2px; accent-color: #e94b7d; }
.row { display: flex; gap: 8px; align-items: center; }
.row select { margin-top: 0; flex: 1; min-width: 0; }
.row .ghost-btn { margin-top: 0; }
.folder-fieldset { margin-bottom: 12px; }
.folder-fieldset:disabled { opacity: 0.6; }
.primary-btn {
  display: block; width: 100%; padding: 11px 16px; border: none; border-radius: 12px;
  background: linear-gradient(135deg, #ff8fb0 0%, #e94b7d 60%, #d63869 100%); color: #fff;
  font: 700 14px/1.3 inherit; cursor: pointer; box-shadow: 0 10px 22px -12px rgba(233, 75, 125, 0.9);
}
.primary-btn:disabled { background: #d8d4cd; box-shadow: none; cursor: default; }
.progress-block { margin-top: 16px; padding-top: 14px; border-top: 1px solid #f0ece7; }
.progress-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 6px; }
#stageText { font-size: 12.5px; font-weight: 700; color: #374151; }
#progressCount { color: #8a8f98; font-size: 12px; font-variant-numeric: tabular-nums; }
.progress-track { height: 8px; border-radius: 999px; background: #efeae2; overflow: hidden; }
.progress-bar { height: 100%; width: 0; border-radius: 999px; background: linear-gradient(90deg, #ff8fb0, #e94b7d); transition: width 0.25s ease; }
.stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 12px 0; }
.stats > div { padding: 9px 10px; border: 1px solid #eee9e2; border-radius: 12px; background: #fff; }
.stats b { display: block; font-size: 18px; line-height: 1.2; font-variant-numeric: tabular-nums; }
.stats span { color: #6b7280; font-size: 11.5px; }
.log-box { border: 1px solid #eee9e2; border-radius: 12px; background: #fff; margin-bottom: 12px; }
.log-box summary { display: flex; align-items: center; justify-content: space-between; padding: 8px 12px; cursor: pointer; font-weight: 700; color: #374151; }
.log-count { color: #8a8f98; font-size: 11.5px; font-weight: 500; }
.log-list { max-height: 170px; padding: 4px 12px 10px; overflow: auto; border-top: 1px solid #f0ece7; font: 11.5px/1.7 ui-monospace, SFMono-Regular, Consolas, monospace; color: #4b5563; }
.log-line { padding: 1px 0; overflow-wrap: anywhere; }
.log-line.is-error { color: #b42318; }
.log-empty { padding: 6px 0; color: #9ca3af; }
.summary { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; padding: 10px 12px; border-radius: 12px; border: 1px solid #c8e7d4; background: #f3fbf6; color: #1f7a4c; font-size: 12.5px; font-weight: 600; }
.summary[hidden] { display: none; }
.results-wrap { overflow-x: auto; border: 1px solid #eee9e2; border-radius: 12px; background: #fff; }
table.results { width: 100%; min-width: 660px; border-collapse: collapse; font-size: 12px; }
table.results th {
  position: sticky; top: 0; padding: 8px 10px; background: #f8f6f2; color: #6b7280; font-size: 11.5px; font-weight: 700; text-align: left; white-space: nowrap;
}
table.results td { padding: 8px 10px; border-top: 1px solid #f4f0ea; vertical-align: top; overflow-wrap: anywhere; }
table.results tr.empty td { color: #9ca3af; text-align: center; padding: 18px 10px; }
.c-idx { width: 34px; color: #8a8f98; font-variant-numeric: tabular-nums; }
.c-song { width: 150px; font-weight: 600; }
.c-status { width: 104px; }
.c-fav { width: 70px; white-space: nowrap; font-variant-numeric: tabular-nums; }
.c-note { width: 150px; color: #6b7280; font-size: 11.5px; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 700; white-space: nowrap; background: #f0ede8; color: #5f6672; }
.badge.is-success { color: #1f7a4c; background: #e6f6ed; }
.badge.is-info { color: #1d4f8f; background: #eaf3fd; }
.badge.is-warn { color: #9a6412; background: #fdf3e3; }
.badge.is-danger { color: #b42318; background: #fdecea; }
.badge.is-neutral { color: #5f6672; background: #f0ede8; }
.video-link { color: #1d4f8f; text-decoration: none; font-weight: 600; }
.video-link:hover { text-decoration: underline; }
.video-meta { margin-top: 2px; color: #8a8f98; font-size: 11px; }
@media (max-width: 640px) {
  .panel { right: 12px; left: 12px; bottom: 72px; width: auto; max-height: 80vh; }
  .launcher { right: 12px; bottom: 12px; }
  .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid { grid-template-columns: 1fr; }
}
`;

  var PANEL_HTML = `
<button class="launcher" id="launcher" type="button" title="打开 B 站歌单收藏助手">♪ <span>歌单收藏</span></button>
<div class="panel" id="panel" hidden>
  <div class="panel-head">
    <div>
      <div class="panel-title">B 站歌单收藏助手 <span class="ver">油猴版</span></div>
      <div class="panel-sub">在当前页面内直接搜索并收藏，无需本地服务</div>
    </div>
    <button class="icon-btn" id="closeBtn" type="button" aria-label="收起面板">×</button>
  </div>
  <div class="status-row">
    <button class="pill" id="biliPill" type="button" data-state="loading" title="点击刷新 B 站登录状态">
      <span class="dot"></span><span id="biliText">B 站：检测中…</span>
    </button>
    <button class="pill" id="neteasePill" type="button" data-state="loading" title="点击在新标签打开网易云音乐登录">
      <span class="dot"></span><span id="neteaseText">网易云：检测中…</span>
    </button>
    <button class="ghost-btn" id="refreshBtn" type="button">刷新状态</button>
  </div>
  <div class="notice" id="notice" hidden></div>
  <div class="panel-body">
    <form id="jobForm" novalidate autocomplete="off">
      <div class="group">
        <div class="group-title">歌曲来源</div>
        <div class="segmented">
          <label><input type="radio" name="sourceType" value="playlist" checked><span>歌单链接</span></label>
          <label><input type="radio" name="sourceType" value="keywords"><span>手写歌名</span></label>
        </div>
      </div>
      <div id="playlistPanel" class="source-panel">
        <label for="playlistUrl">歌单链接</label>
        <input id="playlistUrl" type="url" maxlength="2000" spellcheck="false" placeholder="https://music.163.com/playlist?id=... 或 https://163cn.tv/...">
        <p class="hint">支持 Apple Music 与网易云音乐（music.163.com、163cn.tv 短链）；网易云隐私歌单需先在浏览器登录 music.163.com（点上方“网易云”状态可打开登录页）。</p>
      </div>
      <div id="keywordsPanel" class="source-panel" hidden>
        <label for="keywords">歌名列表</label>
        <textarea id="keywords" rows="4" maxlength="6000" spellcheck="false" placeholder="晴天 周杰伦&#10;唯一 告五人&#10;富士山下 陈奕迅"></textarea>
        <p class="hint">每行一首，也可用英文分号 ; 分隔；写成“歌名 歌手”能提高匹配准确度。最多 50 首。</p>
      </div>
      <div class="grid">
        <div>
          <label for="pages">每首抓取页数</label>
          <input id="pages" type="number" min="1" max="10" step="1" value="2" inputmode="numeric">
          <p class="hint">1 页约 42 条结果，默认 2 页。</p>
        </div>
        <div>
          <label for="limit">只处理前 N 首</label>
          <input id="limit" type="number" min="1" max="500" step="1" inputmode="numeric" placeholder="留空 = 全部">
          <p class="hint">歌单最多处理 500 首。</p>
        </div>
      </div>
      <label class="checkline" for="dryRun"><input id="dryRun" type="checkbox"> 仅预览（不写入收藏夹）</label>
      <fieldset class="group folder-fieldset" id="folderFieldset">
        <legend>目标收藏夹</legend>
        <div class="segmented">
          <label><input type="radio" name="folderMode" value="existing" checked><span>使用已有收藏夹</span></label>
          <label><input type="radio" name="folderMode" value="new"><span>新建收藏夹</span></label>
        </div>
        <div id="existingFolderPanel">
          <div class="row" style="margin-top:8px">
            <select id="folderSelect" disabled><option value="">请先登录 B 站</option></select>
            <button class="ghost-btn" id="refreshFoldersBtn" type="button">刷新列表</button>
          </div>
          <p class="hint" id="folderHint">登录 B 站后会自动读取收藏夹列表。</p>
        </div>
        <div id="newFolderPanel" hidden>
          <input id="newFolderName" type="text" maxlength="50" spellcheck="false" placeholder="输入新收藏夹名称" style="margin-top:8px">
          <p class="hint">最多 50 个字符；如果已存在同名收藏夹，会直接复用。</p>
        </div>
      </fieldset>
      <button class="primary-btn" id="startBtn" type="submit" disabled>开始搜索并收藏</button>
      <p class="hint center">搜索并行进行，收藏按顺序写入并自动限速；运行期间请不要刷新或关闭此标签页。</p>
    </form>
    <div class="progress-block">
      <div class="progress-head"><span id="stageText">等待开始</span><span id="progressCount"></span></div>
      <div class="progress-track" id="progressTrack"><div class="progress-bar" id="progressBar"></div></div>
      <div class="stats">
        <div><b id="statAdded">0</b><span>已加入收藏夹</span></div>
        <div><b id="statExisting">0</b><span>已在收藏夹</span></div>
        <div><b id="statNoRelevant">0</b><span>无相关结果</span></div>
        <div><b id="statFailed">0</b><span>收藏失败</span></div>
      </div>
      <details class="log-box" open>
        <summary><span>运行日志</span><span class="log-count" id="logCount">0 条</span></summary>
        <div class="log-list" id="logList"><div class="log-empty">任务开始后这里会显示实时日志。</div></div>
      </details>
      <div class="summary" id="summaryBox" hidden>
        <span id="summaryText"></span>
        <button class="ghost-btn" id="downloadBtn" type="button" hidden>下载 CSV</button>
      </div>
      <div class="results-wrap">
        <table class="results">
          <thead><tr><th class="c-idx">#</th><th class="c-song">歌曲</th><th class="c-status">状态</th><th>视频</th><th class="c-fav">收藏量</th><th class="c-note">说明</th></tr></thead>
          <tbody id="resultBody"><tr class="empty"><td colspan="6">任务开始后会在这里显示结果</td></tr></tbody>
        </table>
      </div>
    </div>
  </div>
</div>
`;

  function $(id) {
    return el.root ? el.root.getElementById(id) : null;
  }

  function setPill(pill, textEl, kind, text) {
    pill.dataset.state = kind;
    textEl.textContent = text;
  }

  function showNotice(message, kind) {
    if (!message) { clearNotice(); return; }
    el.notice.dataset.kind = kind || "error";
    el.notice.textContent = message;
    el.notice.hidden = false;
  }

  function clearNotice() {
    el.notice.textContent = "";
    el.notice.hidden = true;
    el.notice.removeAttribute("data-kind");
  }

  function sourceType() {
    var checked = el.form.querySelector('input[name="sourceType"]:checked');
    return checked ? checked.value : "playlist";
  }

  function folderMode() {
    var checked = el.form.querySelector('input[name="folderMode"]:checked');
    return checked ? checked.value : "existing";
  }

  function syncSourcePanels() {
    var isPlaylist = sourceType() === "playlist";
    el.playlistPanel.hidden = !isPlaylist;
    el.keywordsPanel.hidden = isPlaylist;
  }

  function syncFolderMode() {
    var existing = folderMode() === "existing";
    el.existingFolderPanel.hidden = !existing;
    el.newFolderPanel.hidden = existing;
  }

  function syncDryRun() {
    el.folderFieldset.disabled = el.dryRun.checked;
    syncStart();
  }

  function syncStart() {
    el.startBtn.disabled = state.jobRunning || state.starting || state.statusLoading || !state.biliLogin;
    if (state.starting) el.startBtn.textContent = "正在提交…";
    else if (state.jobRunning) el.startBtn.textContent = "任务运行中…";
    else if (el.dryRun.checked) el.startBtn.textContent = "开始预览（不收藏）";
    else el.startBtn.textContent = "开始搜索并收藏";
  }

  function syncPanel() {
    el.panel.hidden = !state.panelOpen;
    el.launcher.classList.toggle("is-open", state.panelOpen);
    el.launcher.innerHTML = state.panelOpen ? "× <span>收起</span>" : "♪ <span>歌单收藏</span>";
  }

  function renderNeteaseStatus() {
    if (state.neteaseLogin) {
      setPill(el.neteasePill, el.neteaseText, "ok", "网易云：已登录" + (state.neteaseName ? "（" + state.neteaseName + "）" : ""));
    } else {
      setPill(el.neteasePill, el.neteaseText, "warn", "网易云：未登录");
    }
  }

  function renderBiliStatus() {
    if (state.biliLogin) {
      setPill(el.biliPill, el.biliText, "ok", "B 站：已登录（" + (state.uname || "B 站用户") + "）");
    } else {
      setPill(el.biliPill, el.biliText, "warn", "B 站：未登录");
    }
  }

  function renderFolderOptions(preferred) {
    var select = el.folderSelect;
    select.replaceChildren();
    if (!state.biliLogin) {
      select.append(new Option("请先登录 B 站", ""));
      select.disabled = true;
      el.folderHint.textContent = "登录 B 站后会自动读取你的收藏夹列表。";
      return;
    }
    if (state.foldersLoading) {
      select.append(new Option("正在加载收藏夹…", ""));
      select.disabled = true;
      el.folderHint.textContent = "正在读取收藏夹列表…";
      return;
    }
    if (!state.folders.length) {
      select.append(new Option("暂无收藏夹，请新建一个", ""));
      select.disabled = true;
      el.folderHint.textContent = "当前账号还没有收藏夹，可以切换到“新建收藏夹”。";
      return;
    }
    state.folders.forEach(function (folder) {
      var countText = Number.isInteger(folder.media_count) ? "（" + folder.media_count + " 个内容）" : "";
      select.append(new Option(String(folder.title) + countText, String(folder.id)));
    });
    select.disabled = false;
    var ids = state.folders.map(function (folder) { return String(folder.id); });
    if (preferred && ids.indexOf(preferred) !== -1) select.value = preferred;
    else select.value = ids[0];
    el.folderHint.textContent = "共 " + state.folders.length + " 个收藏夹，请确认选中的是目标收藏夹。";
  }

  async function loadFolders() {
    if (!state.biliLogin || !state.nav || !state.nav.mid) { renderFolderOptions(); return; }
    if (state.foldersLoading) return;
    state.foldersLoading = true;
    var previous = el.folderSelect.value;
    renderFolderOptions(previous);
    try {
      state.folders = await listFolders(state.nav.mid);
    } catch (err) {
      state.folders = [];
      el.folderHint.textContent = "收藏夹加载失败：" + (err && err.message ? err.message : String(err));
    } finally {
      state.foldersLoading = false;
      renderFolderOptions(previous);
    }
  }

  async function refreshStatus() {
    if (state.statusLoading) return;
    state.statusLoading = true;
    setPill(el.biliPill, el.biliText, "loading", "B 站：检测中…");
    setPill(el.neteasePill, el.neteaseText, "loading", "网易云：检测中…");
    el.refreshBtn.disabled = true;
    syncStart();
    try {
      var results = await Promise.allSettled([fetchNav(), fetchNeteaseAccount()]);
      if (results[0].status === "fulfilled") {
        state.nav = results[0].value;
        state.biliLogin = Boolean(state.nav.isLogin);
        state.uname = state.biliLogin ? String(state.nav.uname || "B 站用户") : "";
      } else {
        state.biliLogin = false;
        state.uname = "";
        state.nav = null;
        setPill(el.biliPill, el.biliText, "error", "B 站：连接失败");
        showNotice("获取 B 站登录状态失败：" + (results[0].reason && results[0].reason.message ? results[0].reason.message : "请稍后重试"), "error");
      }
      if (results[0].status === "fulfilled") renderBiliStatus();
      if (results[1].status === "fulfilled") {
        var profile = results[1].value;
        state.neteaseLogin = Boolean(profile);
        state.neteaseName = profile ? String(profile.nickname || "") : "";
      } else {
        state.neteaseLogin = false;
        state.neteaseName = "";
      }
      renderNeteaseStatus();
      if (state.biliLogin) {
        await loadFolders();
      } else {
        state.folders = [];
        renderFolderOptions();
      }
    } finally {
      state.statusLoading = false;
      el.refreshBtn.disabled = false;
      syncStart();
    }
  }

  function fail(field, message) {
    if (field) {
      field.setAttribute("aria-invalid", "true");
      if (!field.disabled) field.focus();
    }
    showNotice(message, "error");
    throw new ValidationError(message);
  }

  function buildPayload() {
    var pagesText = el.pages.value.trim();
    if (!/^\d+$/.test(pagesText)) fail(el.pages, "每首抓取页数必须是 1-10 的整数。");
    var pages = Number(pagesText);
    if (pages < 1 || pages > 10) fail(el.pages, "每首抓取页数必须是 1-10 的整数。");

    var limitText = el.limit.value.trim();
    var limit = null;
    if (limitText !== "") {
      if (!/^\d+$/.test(limitText)) fail(el.limit, "只处理前 N 首必须是 1-" + MAX_SONGS + " 的整数，或留空。");
      limit = Number(limitText);
      if (limit < 1 || limit > MAX_SONGS) fail(el.limit, "只处理前 N 首必须是 1-" + MAX_SONGS + " 的整数，或留空。");
    }

    var dryRun = el.dryRun.checked;
    var payload = { sourceType: sourceType(), pages: pages, limit: limit, dryRun: dryRun };

    if (payload.sourceType === "playlist") {
      var url = el.playlistUrl.value.trim();
      if (!isPlaylistUrl(url)) {
        fail(el.playlistUrl, "请输入有效的歌单链接（Apple Music：https://music.apple.com/...，网易云音乐：https://music.163.com/... 或 https://163cn.tv/...）。");
      }
      payload.playlistUrl = url;
    } else {
      var parts = el.keywords.value.split(/[;\n]+/).map(function (item) { return item.trim(); }).filter(Boolean);
      var unique = [];
      parts.forEach(function (part) { if (unique.indexOf(part) === -1) unique.push(part); });
      if (!unique.length) fail(el.keywords, "请输入至少一个歌名，每行一首。");
      if (unique.length > MAX_MANUAL_KEYWORDS) fail(el.keywords, "关键词数量过多（最多 " + MAX_MANUAL_KEYWORDS + " 个）。");
      if (unique.some(function (item) { return item.length > MAX_KEYWORD_LENGTH; })) fail(el.keywords, "单个关键词最多 " + MAX_KEYWORD_LENGTH + " 个字符。");
      if (unique.some(function (item) { return containsControlChars(item); })) fail(el.keywords, "关键词不能包含控制字符。");
      payload.keywords = unique;
    }

    if (!dryRun) {
      if (folderMode() === "existing") {
        var folderValue = el.folderSelect.value;
        if (!state.folders.length || !/^\d+$/.test(folderValue)) {
          fail(el.folderSelect, "请选择目标收藏夹；如果没有可选收藏夹，请刷新列表或改为新建收藏夹。");
        }
        payload.folderMode = "existing";
        payload.folderId = Number(folderValue);
      } else {
        var name = el.newFolderName.value.trim();
        if (!name) fail(el.newFolderName, "请输入新收藏夹名称。");
        if (name.length > MAX_FOLDER_NAME_LENGTH) fail(el.newFolderName, "收藏夹名称过长（最多 " + MAX_FOLDER_NAME_LENGTH + " 个字符）。");
        if (containsControlChars(name)) fail(el.newFolderName, "收藏夹名称不能包含控制字符。");
        payload.folderMode = "new";
        payload.newFolderName = name;
      }
    }
    return payload;
  }

  function setStage(stage) {
    el.stageText.textContent = stage;
  }

  function setProgress(ratio, current, total, stage) {
    if (stage) el.stageText.textContent = stage;
    el.progressCount.textContent = total > 0 ? current + " / " + total : "";
    var percent = total > 0 ? Math.max(0, Math.min(100, Math.round((ratio || 0) * 100))) : 0;
    el.progressBar.style.width = percent + "%";
  }

  function formatNumber(value) {
    return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
  }

  function categoryClass(status) {
    return STATUS_CATEGORIES[status] || "is-neutral";
  }

  function appendLog(message, isError) {
    if (typeof message !== "string" || !message) return;
    var empty = el.logList.querySelector(".log-empty");
    if (empty) empty.remove();
    var line = document.createElement("div");
    line.className = "log-line" + (isError ? " is-error" : "");
    var now = new Date();
    var prefix = "[" + pad2(now.getHours()) + ":" + pad2(now.getMinutes()) + ":" + pad2(now.getSeconds()) + "] ";
    line.textContent = prefix + message;
    el.logList.append(line);
    el.logList.scrollTop = el.logList.scrollHeight;
    el.logCount.textContent = el.logList.querySelectorAll(".log-line").length + " 条";
  }

  function resetJobView() {
    state.rowEls = new Map();
    state.currentRows = [];
    state.lastRows = null;
    el.resultBody.replaceChildren();
    var emptyRow = document.createElement("tr");
    emptyRow.className = "empty";
    var emptyCell = document.createElement("td");
    emptyCell.colSpan = 6;
    emptyCell.textContent = "任务开始后会在这里显示结果";
    emptyRow.append(emptyCell);
    el.resultBody.append(emptyRow);
    el.logList.replaceChildren();
    var logEmpty = document.createElement("div");
    logEmpty.className = "log-empty";
    logEmpty.textContent = "任务开始后这里会显示实时日志。";
    el.logList.append(logEmpty);
    el.logCount.textContent = "0 条";
    el.summaryBox.hidden = true;
    el.summaryText.textContent = "";
    el.downloadBtn.hidden = true;
    ["statAdded", "statExisting", "statNoRelevant", "statFailed"].forEach(function (id) { el[id].textContent = "0"; });
    setStage("准备中…");
    setProgress(0, 0, 0, null);
  }

  function initResultRows(songs) {
    var tbody = el.resultBody;
    tbody.replaceChildren();
    state.rowEls = new Map();
    state.currentRows = new Array(songs.length);
    songs.forEach(function (song, index) {
      var tr = document.createElement("tr");
      tr.dataset.index = String(index + 1);

      var idxCell = document.createElement("td");
      idxCell.className = "c-idx";
      idxCell.textContent = String(index + 1);

      var songCell = document.createElement("td");
      songCell.className = "c-song";
      songCell.textContent = song.title + (song.artist ? " - " + song.artist : "");

      var statusCell = document.createElement("td");
      statusCell.className = "c-status";
      var badge = document.createElement("span");
      badge.className = "badge is-neutral";
      badge.textContent = "等待搜索";
      statusCell.append(badge);

      var videoCell = document.createElement("td");
      videoCell.className = "c-video";
      videoCell.textContent = "—";

      var favCell = document.createElement("td");
      favCell.className = "c-fav";
      favCell.textContent = "—";

      var noteCell = document.createElement("td");
      noteCell.className = "c-note";
      noteCell.textContent = "";

      tr.append(idxCell, songCell, statusCell, videoCell, favCell, noteCell);
      tbody.append(tr);
      state.rowEls.set(index + 1, { tr: tr, badge: badge, video: videoCell, fav: favCell, note: noteCell });
    });
  }

  function updateResultRow(index, row) {
    var ref = state.rowEls.get(index);
    if (!ref || !row) return;
    ref.badge.textContent = STATUS_LABELS[row.status] || row.status;
    ref.badge.className = "badge " + categoryClass(row.status);
    ref.video.replaceChildren();
    if (row.video) {
      var video = row.video;
      var link = document.createElement("a");
      link.className = "video-link";
      link.rel = "noreferrer noopener";
      link.target = "_blank";
      var safeUrl = "";
      try {
        var parsed = new URL(video.url);
        if (parsed.protocol === "https:" && (parsed.hostname === "www.bilibili.com" || parsed.hostname === "bilibili.com")) safeUrl = parsed.href;
      } catch (e) { safeUrl = ""; }
      if (safeUrl) link.href = safeUrl;
      link.textContent = video.title || "（无标题）";
      var meta = document.createElement("div");
      meta.className = "video-meta";
      meta.textContent = (video.author || "") + (video.bvid ? " · " + video.bvid : "");
      ref.video.append(link, meta);
      ref.fav.textContent = formatNumber(video.favorites);
    } else {
      ref.video.textContent = "—";
      ref.fav.textContent = "—";
    }
    ref.note.textContent = row.message || "";
  }

  function updateStats(rows) {
    var counts = {};
    (rows || []).forEach(function (row) {
      if (!row) return;
      counts[row.status] = (counts[row.status] || 0) + 1;
    });
    el.statAdded.textContent = String(counts.favorited || 0);
    el.statExisting.textContent = String(counts.already_favorited || 0);
    el.statNoRelevant.textContent = String((counts.no_relevant || 0) + (counts.no_result || 0));
    el.statFailed.textContent = String((counts.favorite_failed || 0) + (counts.not_processed || 0));
  }

  function logSearchRow(row, completed, total) {
    var song = "《" + row.song_title + (row.song_artist ? " - " + row.song_artist : "") + "》";
    var label = STATUS_LABELS[row.status] || row.status;
    if (row.video) {
      appendLog("[搜索 " + completed + "/" + total + "] " + song + " 候选 " + row.candidate_count + " 条 → 选中：" +
        row.video.title + "（收藏 " + row.video.favorites + "）" + (row.message ? " | " + row.message : ""));
    } else {
      appendLog("[搜索 " + completed + "/" + total + "] " + song + " " + label + "：" + (row.message || ""));
    }
  }

  async function applyFavorites(rows, csrf, folderId, existingIds, onRow) {
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (!row || !row.video || row.status !== "selected") {
        if (row) onRow(i + 1, row);
        continue;
      }
      if (existingIds.has(row.video.aid)) {
        row.status = "already_favorited";
        row.message = "已在收藏夹中，已跳过";
        onRow(i + 1, row);
        appendLog("[收藏 " + (i + 1) + "/" + rows.length + "] 《" + row.song_title + "》 已在收藏夹，已跳过");
        continue;
      }
      var result;
      try {
        result = await favoriteOne(csrf, folderId, row.video);
      } catch (err) {
        if (err instanceof RiskError) {
          row.status = "favorite_failed";
          row.message = err.message;
          onRow(i + 1, row);
          appendLog("[收藏 " + (i + 1) + "/" + rows.length + "] 《" + row.song_title + "》 " + err.message, true);
          for (var j = i + 1; j < rows.length; j++) {
            if (rows[j] && rows[j].status === "selected") {
              rows[j].status = "not_processed";
              rows[j].message = "因风控中止，未执行收藏";
            }
            if (rows[j]) onRow(j + 1, rows[j]);
          }
          break;
        }
        result = { status: "favorite_failed", message: "收藏请求失败：" + (err && err.message ? err.message : String(err)) };
      }
      row.status = result.status;
      row.message = result.message;
      if (row.status === "favorited") existingIds.add(row.video.aid);
      onRow(i + 1, row);
      appendLog("[收藏 " + (i + 1) + "/" + rows.length + "] 《" + row.song_title + "》 " +
        (STATUS_LABELS[row.status] || row.status) + (row.message ? "：" + row.message : ""), row.status === "favorite_failed");
      if (i < rows.length - 1) await sleep(FAVORITE_DELAY_MS);
    }
  }

  function downloadCsv(rows) {
    var csv = buildCsv(rows);
    var blob = new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8" });
    var url = URL.createObjectURL(blob);
    var link = document.createElement("a");
    link.href = url;
    link.download = "bilibili_fav_" + timestampText(new Date()) + ".csv";
    link.style.display = "none";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 5000);
  }

  async function handleStart(event) {
    event.preventDefault();
    clearNotice();
    if (state.starting || state.jobRunning) return;
    var payload;
    try {
      payload = buildPayload();
    } catch (err) {
      if (err instanceof ValidationError) return;
      throw err;
    }
    if (!state.biliLogin) {
      showNotice("请先在本页面登录 B 站，然后点“刷新状态”。", "error");
      return;
    }
    var csrf = "";
    if (!payload.dryRun) {
      csrf = getCookie("bili_jct");
      if (!csrf) {
        showNotice("未获取到 bili_jct，请刷新 B 站页面或重新登录后再试。", "error");
        return;
      }
    }

    state.starting = true;
    state.jobRunning = true;
    syncStart();
    resetJobView();
    try {
      var wbiKeys = getWbiKeys(state.nav);
      if (!wbiKeys) {
        state.nav = await fetchNav();
        wbiKeys = getWbiKeys(state.nav);
      }
      if (!wbiKeys) appendLog("提示：未获取到 WBI 签名密钥，仅使用普通搜索接口。");

      var songs;
      if (payload.sourceType === "playlist") {
        setStage("正在解析歌单…");
        var loaded;
        try {
          loaded = await loadPlaylist(payload.playlistUrl);
        } catch (err) {
          if (err instanceof NeteaseAuthError) {
            throw new ApiError(err.message + "。可点击上方“网易云”状态按钮打开 music.163.com 登录，登录后回到本页点“刷新状态”重试。");
          }
          throw err;
        }
        songs = loaded.songs;
        appendLog("已解析歌单《" + loaded.name + "》，共 " + songs.length + " 首歌曲");
        if (songs.length > MAX_SONGS) {
          songs = songs.slice(0, MAX_SONGS);
          appendLog("歌单超过上限，仅保留前 " + MAX_SONGS + " 首");
        }
      } else {
        songs = payload.keywords.map(function (keyword) { return { title: keyword, artist: "" }; });
      }
      if (payload.limit) songs = songs.slice(0, payload.limit);
      if (!songs.length) throw new ApiError("没有可搜索的歌曲");

      var folderId = 0;
      var folderTitle = "";
      var existingIds = new Set();
      if (!payload.dryRun) {
        if (payload.folderMode === "existing") {
          var chosen = null;
          for (var f = 0; f < state.folders.length; f++) {
            if (String(state.folders[f].id) === String(payload.folderId)) { chosen = state.folders[f]; break; }
          }
          if (!chosen) throw new ApiError("所选收藏夹不存在，请刷新收藏夹列表后重试");
          folderId = chosen.id;
          folderTitle = String(chosen.title || "");
        } else {
          var title = payload.newFolderName;
          var same = null;
          for (var k = 0; k < state.folders.length; k++) {
            if (String(state.folders[k].title) === title) { same = state.folders[k]; break; }
          }
          if (same) {
            folderId = same.id;
            folderTitle = title;
            appendLog("已存在同名收藏夹「" + title + "」，将直接使用");
          } else {
            folderId = await createFolder(csrf, title);
            folderTitle = title;
            appendLog("已新建收藏夹「" + title + "」");
            state.folders.push({ id: folderId, title: title, media_count: 0 });
            renderFolderOptions(String(folderId));
          }
        }
        try {
          existingIds = await fetchExistingIds(folderId);
        } catch (err) {
          appendLog("警告：无法读取收藏夹已有内容，将无法跳过已收藏视频（" + (err && err.message ? err.message : String(err)) + "）", true);
        }
        appendLog("目标收藏夹：「" + folderTitle + "」");
      }

      var total = songs.length;
      appendLog("开始搜索 " + total + " 首歌曲：每首抓取 " + payload.pages + " 页，并发 " + SEARCH_CONCURRENCY);
      initResultRows(songs);
      setProgress(0, 0, total, "正在搜索歌曲…");

      var rows = await searchAll(songs, payload.pages, wbiKeys, DEFAULT_PRIORITY_KEYWORDS, function (completed, allTotal, index, row) {
        state.currentRows[index] = row;
        updateResultRow(index + 1, row);
        updateStats(state.currentRows);
        setProgress(completed / allTotal, completed, allTotal, "正在搜索歌曲…");
        logSearchRow(row, completed, allTotal);
      });
      markDuplicateRows(rows);
      state.currentRows = rows;

      if (payload.dryRun) {
        rows.forEach(function (row, index) {
          if (row && row.status === "selected") {
            row.status = "dry_run";
            row.message = "dry-run 模式，未执行收藏";
            updateResultRow(index + 1, row);
          }
        });
        updateStats(rows);
      } else {
        appendLog("搜索完成，开始写入收藏夹…");
        var favDone = 0;
        setProgress(0, 0, total, "正在写入收藏夹…");
        await applyFavorites(rows, csrf, folderId, existingIds, function (index, row) {
          if (!row) return;
          favDone = Math.max(favDone, index);
          updateResultRow(index, row);
          updateStats(rows);
          setProgress(favDone / total, favDone, total, "正在写入收藏夹…");
        });
        updateStats(rows);
      }

      state.lastRows = rows;
      var counts = {};
      rows.forEach(function (row) {
        if (row) counts[row.status] = (counts[row.status] || 0) + 1;
      });
      var summary;
      if (payload.dryRun) {
        summary = "共处理 " + rows.length + " 首歌曲，未执行收藏。";
      } else {
        var failed = (counts.favorite_failed || 0) + (counts.not_processed || 0);
        summary = "已加入收藏夹 " + (counts.favorited || 0) + " 个，已在收藏夹 " + (counts.already_favorited || 0) +
          " 个，重复命中 " + (counts.duplicate || 0) + " 首，无相关结果 " + (counts.no_relevant || 0) +
          " 首，收藏失败 " + failed + " 个，搜索失败 " + (counts.search_failed || 0) + " 首。";
      }
      el.summaryBox.hidden = false;
      el.summaryText.textContent = summary;
      el.downloadBtn.hidden = false;
      el.downloadBtn.textContent = "下载 CSV";
      setProgress(1, rows.length, rows.length, "任务完成");
      appendLog("任务完成：" + summary);
    } catch (err) {
      var message = err && err.message ? err.message : String(err);
      if (err instanceof ValidationError) return;
      showNotice(message, "error");
      setStage("任务失败");
      appendLog(message, true);
    } finally {
      state.starting = false;
      state.jobRunning = false;
      syncStart();
    }
  }

  function bindEvents() {
    el.launcher.addEventListener("click", function () {
      state.panelOpen = !state.panelOpen;
      syncPanel();
      if (state.panelOpen && !state.nav) refreshStatus();
    });
    el.closeBtn.addEventListener("click", function () {
      state.panelOpen = false;
      syncPanel();
    });
    el.refreshBtn.addEventListener("click", function () {
      clearNotice();
      refreshStatus();
    });
    el.biliPill.addEventListener("click", function () {
      clearNotice();
      refreshStatus();
    });
    el.neteasePill.addEventListener("click", function () {
      window.open("https://music.163.com/", "_blank", "noopener");
      showNotice("已在新标签打开网易云音乐，请扫码登录；登录完成后回到本页点“刷新状态”。", "info");
    });
    el.refreshFoldersBtn.addEventListener("click", function () {
      clearNotice();
      loadFolders();
    });
    el.form.addEventListener("submit", handleStart);
    el.form.addEventListener("change", function (event) {
      var target = event.target;
      if (!target || !target.name && !target.id) return;
      if (target.getAttribute) target.removeAttribute("aria-invalid");
      if (target.name === "sourceType") syncSourcePanels();
      else if (target.name === "folderMode") syncFolderMode();
      else if (target === el.dryRun) syncDryRun();
    });
    el.form.addEventListener("input", function (event) {
      var target = event.target;
      if (target && target.getAttribute) target.removeAttribute("aria-invalid");
    });
    el.downloadBtn.addEventListener("click", function () {
      if (state.lastRows) downloadCsv(state.lastRows);
    });
  }

  function initUi() {
    if (document.getElementById("bili-fav-helper-root")) return;
    var host = document.createElement("div");
    host.id = "bili-fav-helper-root";
    document.body.appendChild(host);
    var root = host.attachShadow({ mode: "open" });
    var style = document.createElement("style");
    style.textContent = STYLE_TEXT;
    root.appendChild(style);
    var wrapper = document.createElement("div");
    wrapper.innerHTML = PANEL_HTML;
    root.appendChild(wrapper);
    el.root = root;
    ["launcher", "panel", "closeBtn", "biliPill", "biliText", "neteasePill", "neteaseText", "refreshBtn",
      "notice", "jobForm", "playlistPanel", "playlistUrl", "keywordsPanel", "keywords", "pages", "limit",
      "dryRun", "folderFieldset", "existingFolderPanel", "newFolderPanel", "folderSelect", "refreshFoldersBtn",
      "folderHint", "newFolderName", "startBtn", "stageText", "progressCount", "progressTrack", "progressBar",
      "statAdded", "statExisting", "statNoRelevant", "statFailed", "logCount", "logList", "summaryBox",
      "summaryText", "downloadBtn", "resultBody"
    ].forEach(function (id) { el[id] = root.getElementById(id); });
    el.form = el.jobForm;
    state.panelOpen = false;
    bindEvents();
    syncSourcePanels();
    syncFolderMode();
    syncDryRun();
    syncPanel();
    resetJobView();
    syncStart();
  }

  function whenReady(fn) {
    if (document.body) { fn(); return; }
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn, { once: true });
    } else {
      fn();
    }
  }

  // ===================== 导出（仅用于本地测试） / 初始化 =====================
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      md5: md5,
      wbiQuery: wbiQuery,
      getWbiKeys: getWbiKeys,
      normalizeMatchText: normalizeMatchText,
      songCoreTitle: songCoreTitle,
      artistTokens: artistTokens,
      phraseInTitle: phraseInTitle,
      relevanceLevel: relevanceLevel,
      selectBestVideo: selectBestVideo,
      parseVideo: parseVideo,
      parseSearchPayload: parseSearchPayload,
      parseApplePlaylistHtml: parseApplePlaylistHtml,
      normalizeNeteaseTracks: normalizeNeteaseTracks,
      extractNeteaseId: extractNeteaseId,
      isNeteaseUrl: isNeteaseUrl,
      isAppleUrl: isAppleUrl,
      isPlaylistUrl: isPlaylistUrl,
      csvSafe: csvSafe,
      buildCsv: buildCsv,
      fetchSearchPage: fetchSearchPage,
      searchKeyword: searchKeyword,
      markDuplicateRows: markDuplicateRows,
      loadNeteasePlaylist: loadNeteasePlaylist,
      loadApplePlaylist: loadApplePlaylist,
      loadPlaylist: loadPlaylist,
      fetchNeteaseAccount: fetchNeteaseAccount
    };
  }

  if (typeof window !== "undefined" && typeof document !== "undefined" &&
      /(^|\.)bilibili\.com$/i.test(location.hostname)) {
    whenReady(initUi);
  }
})();
