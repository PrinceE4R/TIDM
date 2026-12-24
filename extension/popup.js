const HOST_NAME = "com.tidm.host";
const STORAGE_KEY_AUTO = "autoCaptureDownloads";

const sendBtn = document.getElementById("sendBtn");
const mediaEmpty = document.getElementById("mediaEmpty");
const mediaBox = document.getElementById("mediaBox");
const mediaState = document.getElementById("mediaState");
const mediaKind = document.getElementById("mediaKind");
const mediaTitle = document.getElementById("mediaTitle");
const sendMediaBtn = document.getElementById("sendMediaBtn");
const autoToggle = document.getElementById("autoCaptureToggle");
const statusEl = document.getElementById("status");

let detectedMedia = null;

function setStatus(text, cls = "") {
  statusEl.className = cls;
  statusEl.textContent = text;
}

function isAllowedUrl(url) {
  return typeof url === "string" && /^(https?:\/\/|magnet:\?)/i.test(url.trim());
}

function flashBadge(text, color) {
  try {
    chrome.action.setBadgeText({ text });
    chrome.action.setBadgeBackgroundColor({ color });
    setTimeout(() => chrome.action.setBadgeText({ text: "" }), 2500);
  } catch (_err) {
    // Ignore badge errors
  }
}

// Call Native Messaging directly from the popup page — avoids MV3 service-worker
// sleep/port-close races ("The message port closed before a response was received.").
function sendDirectToHost(payload, okMessage) {
  chrome.runtime.sendNativeMessage(HOST_NAME, payload, (resp) => {
    if (chrome.runtime.lastError) {
      flashBadge("ERR", "#FF3333");
      setStatus(chrome.runtime.lastError.message, "err");
      return;
    }
    if (resp && resp.ok) {
      flashBadge("OK", "#00FF66");
      setStatus(okMessage, "ok");
      setTimeout(() => window.close(), 700);
    } else {
      flashBadge("ERR", "#FF3333");
      setStatus((resp && resp.error) || "Run: tidm --install-browser <ID>", "err");
    }
  });
}

function showMedia(info) {
  if (!info || !info.found || !info.url) {
    detectedMedia = null;
    mediaBox.classList.remove("visible", "paused");
    mediaEmpty.style.display = "block";
    return;
  }
  detectedMedia = info;
  mediaEmpty.style.display = "none";
  mediaBox.classList.add("visible");
  if (info.playing) {
    mediaBox.classList.remove("paused");
    mediaState.textContent = "● PLAYING";
  } else {
    mediaBox.classList.add("paused");
    mediaState.textContent = "● DETECTED";
  }
  mediaKind.textContent = info.kind || "MEDIA";
  mediaTitle.textContent = info.title || info.url;
  mediaTitle.title = info.title || info.url;
}

function scoreCandidate(info) {
  if (!info || !info.found || !info.url) return -1;
  let score = 0;
  if (info.playing) score += 100;
  if (info.source === "video" || info.source === "audio") score += 40;
  else if (info.source === "network-stream") score += 35;
  else if (info.source === "stream") score += 30;
  else if (info.source === "og") score += 10;
  // Prefer specific media URL over matching the bare top-level webpage
  if (info.referer && info.url !== info.referer) score += 15;
  return score;
}

function queryTabMedia() {
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs && tabs[0];
    if (!tab || !tab.id || !/^https?:\/\//i.test(tab.url || "")) {
      showMedia(null);
      return;
    }

    // Prefer executeScript across ALL frames so embedded iframe players & already-open tabs work!
    if (chrome.scripting && chrome.scripting.executeScript) {
      chrome.scripting.executeScript(
        { target: { tabId: tab.id, allFrames: true }, files: ["content.js"] },
        () => {
          void chrome.runtime.lastError;
          chrome.scripting.executeScript(
            {
              target: { tabId: tab.id, allFrames: true },
              func: () => (typeof window.__TIDM_DETECT_PLAYING__ === "function" ? window.__TIDM_DETECT_PLAYING__() : null)
            },
            (results) => {
              if (chrome.runtime.lastError || !Array.isArray(results)) {
                chrome.tabs.sendMessage(tab.id, { type: "TIDM_GET_PLAYING_MEDIA" }, (resp) => {
                  if (chrome.runtime.lastError) showMedia(null);
                  else showMedia(resp);
                });
                return;
              }
              let best = null;
              let bestScore = -1;
              for (const entry of results) {
                const candidate = entry && entry.result;
                const sc = scoreCandidate(candidate);
                if (sc > bestScore) {
                  bestScore = sc;
                  best = candidate;
                }
              }
              showMedia(best);
            }
          );
        }
      );
      return;
    }

    chrome.tabs.sendMessage(tab.id, { type: "TIDM_GET_PLAYING_MEDIA" }, (resp) => {
      if (chrome.runtime.lastError) showMedia(null);
      else showMedia(resp);
    });
  });
}

if (chrome.storage && chrome.storage.local) {
  chrome.storage.local.get({ [STORAGE_KEY_AUTO]: false }, (items) => {
    if (chrome.runtime.lastError) return;
    autoToggle.checked = Boolean(items[STORAGE_KEY_AUTO]);
  });
}

autoToggle.addEventListener("change", () => {
  const enabled = autoToggle.checked;
  if (!chrome.storage || !chrome.storage.local) {
    setStatus("Storage unavailable.", "err");
    return;
  }
  chrome.storage.local.set({ [STORAGE_KEY_AUTO]: enabled }, () => {
    if (chrome.runtime.lastError) {
      setStatus(chrome.runtime.lastError.message, "err");
      autoToggle.checked = !enabled;
      return;
    }
    setStatus(
      enabled ? "AUTO-CAPTURE ON (HTTP/HTTPS)" : "AUTO-CAPTURE OFF",
      enabled ? "ok" : ""
    );
  });
});

sendBtn.addEventListener("click", () => {
  setStatus("SENDING...");
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs && tabs[0];
    if (!tab || !isAllowedUrl(tab.url)) {
      setStatus("Active tab is not an HTTP/HTTPS URL.", "err");
      return;
    }
    sendDirectToHost(
      {
        url: tab.url,
        referer: tab.url,
        title: tab.title || "",
        user_agent: navigator.userAgent || ""
      },
      "SENT TO TIDM."
    );
  });
});

sendMediaBtn.addEventListener("click", () => {
  if (!detectedMedia || !detectedMedia.url || !isAllowedUrl(detectedMedia.url)) {
    setStatus("No valid media URL detected.", "err");
    return;
  }
  setStatus("SENDING MEDIA...");
  sendDirectToHost(
    {
      url: detectedMedia.url,
      referer: isAllowedUrl(detectedMedia.referer) ? detectedMedia.referer : detectedMedia.url,
      title: String(detectedMedia.title || ""),
      user_agent: navigator.userAgent || ""
    },
    "MEDIA SENT TO TIDM."
  );
});

queryTabMedia();
