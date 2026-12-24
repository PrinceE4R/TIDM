const HOST_NAME = "com.tidm.host";
const MENU_ID = "tidm-download";
const MENU_CONTEXTS = ["link", "image", "video", "audio", "page", "frame"];
const STORAGE_KEY_AUTO = "autoCaptureDownloads";

let autoCaptureEnabled = false;
const handledDownloadIds = new Set();
// Recently right-clicked <img> URLs so "Save image as..." is never hijacked by auto-capture
const recentImageContextUrls = new Map(); // url -> expiresAtMs
const IMAGE_CONTEXT_TTL_MS = 120 * 1000;

const IMAGE_EXT_RE = /\.(jpe?g|png|webp|gif|avif|bmp|svg|ico|tiff?|jfif)(?:$|[?#])/i;
const IMAGE_QUERY_FORMAT_RE = /[?&](?:format|fm|ext)=(jpe?g|png|webp|gif|avif|bmp)(?:&|$)/i;

function hydrateAutoCapture() {
  return new Promise((resolve) => {
    if (!chrome.storage || !chrome.storage.local) {
      resolve(autoCaptureEnabled);
      return;
    }
    chrome.storage.local.get({ [STORAGE_KEY_AUTO]: false }, (items) => {
      if (chrome.runtime.lastError) {
        resolve(autoCaptureEnabled);
        return;
      }
      autoCaptureEnabled = Boolean(items[STORAGE_KEY_AUTO]);
      resolve(autoCaptureEnabled);
    });
  });
}

if (chrome.storage && chrome.storage.onChanged) {
  chrome.storage.onChanged.addListener((changes, areaName) => {
    if (areaName === "local" && changes[STORAGE_KEY_AUTO]) {
      autoCaptureEnabled = Boolean(changes[STORAGE_KEY_AUTO].newValue);
    }
  });
}

hydrateAutoCapture();

function ensureContextMenu() {
  // Atomic update-or-create avoids removeAll() races that made the menu disappear in MV3
  try {
    chrome.contextMenus.update(
      MENU_ID,
      {
        title: "Download with TIDM",
        contexts: MENU_CONTEXTS
      },
      () => {
        if (chrome.runtime.lastError) {
          chrome.contextMenus.create(
            {
              id: MENU_ID,
              title: "Download with TIDM",
              contexts: MENU_CONTEXTS
            },
            () => {
              void chrome.runtime.lastError;
            }
          );
        }
      }
    );
  } catch (_err) {
    // Never let a menu registration race crash the service worker
  }
}

chrome.runtime.onInstalled.addListener(() => {
  ensureContextMenu();
  hydrateAutoCapture();
});

chrome.runtime.onStartup.addListener(() => {
  ensureContextMenu();
  hydrateAutoCapture();
});

ensureContextMenu();

function isAllowedUrl(url) {
  if (!url || typeof url !== "string") return false;
  return /^(https?:\/\/|magnet:\?)/i.test(url.trim());
}

function isInterceptableHttpUrl(url) {
  if (!url || typeof url !== "string") return false;
  return /^https?:\/\//i.test(url.trim());
}

function isStreamingPage(url) {
  return /(youtube\.com|youtu\.be|vimeo\.com|twitch\.tv|reddit\.com|x\.com|twitter\.com|instagram\.com|tiktok\.com|soundcloud\.com|dailymotion\.com|bilibili\.com)/i.test(
    url || ""
  );
}

function markRecentImageContext(url) {
  if (!isInterceptableHttpUrl(url)) return;
  const now = Date.now();
  // Prune expired
  for (const [k, exp] of recentImageContextUrls.entries()) {
    if (exp <= now) recentImageContextUrls.delete(k);
  }
  recentImageContextUrls.set(url.trim(), now + IMAGE_CONTEXT_TTL_MS);
  if (recentImageContextUrls.size > 50) {
    const oldest = recentImageContextUrls.keys().next().value;
    recentImageContextUrls.delete(oldest);
  }
}

function wasRecentlyRightClickedImage(url) {
  if (!url) return false;
  const exp = recentImageContextUrls.get(url.trim());
  if (!exp) return false;
  if (Date.now() > exp) {
    recentImageContextUrls.delete(url.trim());
    return false;
  }
  return true;
}

function isImageDownload(item, targetUrl) {
  const mime = String(item.mime || "").toLowerCase();
  if (mime.startsWith("image/")) return true;
  if (item.filename && IMAGE_EXT_RE.test(item.filename)) return true;
  if (IMAGE_EXT_RE.test(targetUrl)) return true;
  if (IMAGE_QUERY_FORMAT_RE.test(targetUrl)) return true;
  if (wasRecentlyRightClickedImage(targetUrl)) return true;
  if (item.url && wasRecentlyRightClickedImage(item.url)) return true;
  return false;
}

function flashBadge(text, color) {
  try {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color });
    setTimeout(() => chrome.action.setBadgeText({ text: "" }), 2500);
  } catch (_err) {
    // Ignore badge errors on restricted pages
  }
}

function sendToTidm(payload) {
  return new Promise((resolve) => {
    chrome.runtime.sendNativeMessage(HOST_NAME, payload, (response) => {
      if (chrome.runtime.lastError) {
        flashBadge("ERR", "#FF3333");
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      if (response && response.ok) {
        flashBadge("OK", "#00FF66");
        resolve(response);
      } else {
        flashBadge("ERR", "#FF3333");
        resolve(response || { ok: false, error: "Host rejected request." });
      }
    });
  });
}

function queryContentScript(tabId, messageType, frameId) {
  return new Promise((resolve) => {
    if (!tabId) return resolve(null);
    const opts = typeof frameId === "number" ? { frameId } : undefined;
    const cb = (resp) => {
      if (chrome.runtime.lastError) {
        resolve(null);
      } else {
        resolve(resp || null);
      }
    };
    if (opts) {
      chrome.tabs.sendMessage(tabId, { type: messageType }, opts, cb);
    } else {
      chrome.tabs.sendMessage(tabId, { type: messageType }, cb);
    }
  });
}

function pauseBrowserDownload(downloadId) {
  return new Promise((resolve) => {
    chrome.downloads.pause(downloadId, () => {
      resolve(!chrome.runtime.lastError);
    });
  });
}

function resumeBrowserDownload(downloadId) {
  return new Promise((resolve) => {
    chrome.downloads.resume(downloadId, () => {
      void chrome.runtime.lastError;
      resolve();
    });
  });
}

function cancelAndEraseBrowserDownload(downloadId) {
  return new Promise((resolve) => {
    chrome.downloads.cancel(downloadId, () => {
      void chrome.runtime.lastError;
      chrome.downloads.erase({ id: downloadId }, () => {
        void chrome.runtime.lastError;
        resolve();
      });
    });
  });
}

function basenameOf(filepath) {
  if (!filepath || typeof filepath !== "string") return "";
  const parts = filepath.replace(/\\/g, "/").split("/");
  return parts[parts.length - 1] || "";
}

// Auto-capture listener: pauses new HTTP downloads -> hands off to TIDM -> cancels+erases ONLY on success.
// NEVER hijacks "Save image as..." or image/blob/data/chrome/file downloads!
if (chrome.downloads && chrome.downloads.onCreated) {
  chrome.downloads.onCreated.addListener(async (item) => {
    if (!item || typeof item.id !== "number") return;
    if (handledDownloadIds.has(item.id)) return;
    if (item.byExtensionId && item.byExtensionId === chrome.runtime.id) return;
    if (item.state && item.state !== "in_progress") return;

    const enabled = await hydrateAutoCapture();
    if (!enabled) return;

    const targetUrl = item.finalUrl || item.url || "";
    if (!isInterceptableHttpUrl(targetUrl)) return;
    if (isImageDownload(item, targetUrl)) return;

    handledDownloadIds.add(item.id);
    if (handledDownloadIds.size > 200) {
      const oldest = handledDownloadIds.values().next().value;
      handledDownloadIds.delete(oldest);
    }

    const paused = await pauseBrowserDownload(item.id);
    const res = await sendToTidm({
      url: targetUrl,
      referer: isInterceptableHttpUrl(item.referrer) ? item.referrer : "",
      title: basenameOf(item.filename),
      user_agent: navigator.userAgent || ""
    });

    if (res && res.ok) {
      await cancelAndEraseBrowserDownload(item.id);
    } else if (paused) {
      flashBadge("!", "#FFB000");
      await resumeBrowserDownload(item.id);
    }
  });
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== MENU_ID) return;

  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  const title = (tab && tab.title) || "";
  const media = await queryContentScript(tab && tab.id, "TIDM_GET_MEDIA_INFO", info.frameId);
  const ctx = (media && media.context) || {};

  let targetUrl = "";

  // Respect EXACTLY what the user right-clicked on!
  if (info.mediaType === "image") {
    if (info.srcUrl && isAllowedUrl(info.srcUrl)) {
      targetUrl = info.srcUrl;
    } else if (ctx.imageUrl && isAllowedUrl(ctx.imageUrl)) {
      targetUrl = ctx.imageUrl;
    }
  } else if (info.mediaType === "video" || info.mediaType === "audio") {
    if (isStreamingPage(pageUrl)) {
      targetUrl = pageUrl;
    } else if (info.srcUrl && isAllowedUrl(info.srcUrl)) {
      targetUrl = info.srcUrl;
    } else if (ctx.videoUrl && isAllowedUrl(ctx.videoUrl)) {
      targetUrl = ctx.videoUrl;
    } else if (ctx.audioUrl && isAllowedUrl(ctx.audioUrl)) {
      targetUrl = ctx.audioUrl;
    } else if (isAllowedUrl(pageUrl)) {
      targetUrl = pageUrl;
    }
  } else if (info.linkUrl && isAllowedUrl(info.linkUrl)) {
    targetUrl = info.linkUrl;
  } else if (info.srcUrl && isAllowedUrl(info.srcUrl)) {
    targetUrl = info.srcUrl;
  } else if (ctx.imageUrl && isAllowedUrl(ctx.imageUrl)) {
    // Pierced overlay div over an image (e.g. X/Twitter, Instagram, Pinterest)
    targetUrl = ctx.imageUrl;
  } else if (media && media.mediaUrl && isAllowedUrl(media.mediaUrl)) {
    targetUrl = media.mediaUrl;
  } else if (isAllowedUrl(pageUrl)) {
    targetUrl = pageUrl;
  }

  if (!isAllowedUrl(targetUrl)) {
    flashBadge("!", "#FFB000");
    return;
  }

  await sendToTidm({
    url: targetUrl,
    referer: isAllowedUrl(pageUrl) ? pageUrl : "",
    title,
    user_agent: navigator.userAgent || ""
  });
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg) return;

  if (msg.type === "TIDM_MARK_IMAGE_CONTEXT") {
    markRecentImageContext(msg.url);
    sendResponse({ ok: true });
    return;
  }

  if (msg.type === "TIDM_SEND_CURRENT_TAB") {
    chrome.tabs.query({ active: true, currentWindow: true }, async (tabs) => {
      const tab = tabs && tabs[0];
      if (!tab || !isAllowedUrl(tab.url)) {
        sendResponse({ ok: false, error: "Active tab is not an HTTP/HTTPS URL." });
        return;
      }
      const res = await sendToTidm({
        url: tab.url,
        referer: tab.url,
        title: tab.title || "",
        user_agent: navigator.userAgent || ""
      });
      sendResponse(res);
    });
    return true;
  }

  if (msg.type === "TIDM_SEND_URL") {
    if (!isAllowedUrl(msg.url)) {
      sendResponse({ ok: false, error: "Unsupported URL." });
      return;
    }
    sendToTidm({
      url: msg.url,
      referer: isAllowedUrl(msg.referer) ? msg.referer : "",
      title: String(msg.title || ""),
      user_agent: navigator.userAgent || ""
    })
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
});
