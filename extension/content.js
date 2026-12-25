// Lightweight non-intrusive media & right-click helper.
// Never mutates the DOM, never reads cookies, credentials, or form inputs.
(() => {
  if (window.__TIDM_CONTENT_LOADED__) return;
  window.__TIDM_CONTENT_LOADED__ = true;

  let lastContext = {
    imageUrl: "",
    videoUrl: "",
    audioUrl: "",
    linkUrl: "",
    timestamp: 0
  };

  const STREAM_HOSTS_RE =
    /(youtube\.com|youtu\.be|vimeo\.com|twitch\.tv|reddit\.com|x\.com|twitter\.com|instagram\.com|tiktok\.com|soundcloud\.com|dailymotion\.com|bilibili\.com)/i;

  const DIRECT_MEDIA_RES_RE =
    /\.(?:m3u8|mpd|mp4|webm|m4a|mp3|ogg|opus|flac|wav|mov)(?:$|[?#])/i;

  const IGNORE_SEGMENT_RE =
    /(?:googlevideo\.com|doubleclick\.net|googlesyndication\.com|\.(?:ts|m4s|vtt|srt|jpg|jpeg|png|webp|gif)(?:$|[?#]))/i;

  function isHttpUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url.trim());
  }

  function absoluteHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return "";
    const trimmed = raw.trim();
    if (!trimmed) return "";
    try {
      const abs = new URL(trimmed, location.href).href;
      return isHttpUrl(abs) ? abs : "";
    } catch (_err) {
      return "";
    }
  }

  function bestImageSrc(img) {
    if (!img) return "";
    const cur = absoluteHttpUrl(img.currentSrc || img.src || "");
    if (cur) return cur;
    const srcset = img.getAttribute && img.getAttribute("srcset");
    if (srcset) {
      const parts = srcset
        .split(",")
        .map((s) => s.trim().split(/\s+/)[0])
        .filter(Boolean);
      for (let i = parts.length - 1; i >= 0; i--) {
        const u = absoluteHttpUrl(parts[i]);
        if (u) return u;
      }
    }
    return "";
  }

  function mediaElementSrc(el) {
    if (!el) return "";
    const cur = absoluteHttpUrl(el.currentSrc || el.src || "");
    if (cur) return cur;
    const srcEl = el.querySelector && el.querySelector("source[src]");
    return srcEl ? absoluteHttpUrl(srcEl.getAttribute("src")) : "";
  }

  function cssBgImageUrl(el) {
    if (!el || el.nodeType !== 1) return "";
    try {
      const bg = getComputedStyle(el).backgroundImage || "";
      const m = bg.match(/url\((["']?)(https?:\/\/[^"')]+)\1\)/i);
      return m && m[2] ? m[2] : "";
    } catch (_err) {
      return "";
    }
  }

  function isStreamingHost(href) {
    return STREAM_HOSTS_RE.test(href || "");
  }

  function isSpecificWatchUrl(href) {
    try {
      const u = new URL(href);
      const host = u.hostname.toLowerCase();
      const path = u.pathname;
      if (host === "youtu.be" && path.length > 1) return true;
      if (host.endsWith("youtube.com")) {
        return (
          (path === "/watch" && u.searchParams.has("v")) ||
          path.startsWith("/shorts/") ||
          path.startsWith("/live/") ||
          path.startsWith("/embed/")
        );
      }
      if (host.endsWith("x.com") || host.endsWith("twitter.com")) {
        return /\/status\/\d+/.test(path);
      }
      if (host.endsWith("reddit.com")) {
        return /\/comments\//.test(path);
      }
      if (host.endsWith("instagram.com")) {
        return /\/(?:reel|p|tv)\//.test(path);
      }
      if (host.endsWith("tiktok.com")) {
        return /\/video\/\d+/.test(path);
      }
      if (host.endsWith("vimeo.com")) {
        return /\/\d+/.test(path);
      }
      if (host.endsWith("soundcloud.com")) {
        const segs = path.split("/").filter(Boolean);
        return segs.length >= 2 && !["discover", "feed", "search", "library"].includes(segs[0]);
      }
      if (host.endsWith("twitch.tv")) {
        return /\/videos\/\d+/.test(path) || /\/clip\//.test(path) || path.split("/").filter(Boolean).length >= 1;
      }
      if (host.endsWith("dailymotion.com")) {
        return /\/video\//.test(path);
      }
      if (host.endsWith("bilibili.com")) {
        return /\/video\//.test(path);
      }
      return false;
    } catch (_err) {
      return false;
    }
  }

  function cleanYouTubeWatchUrl(raw) {
    try {
      const u = new URL(raw, location.href);
      const v = u.searchParams.get("v");
      if (v && u.hostname.endsWith("youtube.com")) {
        const host = u.hostname.includes("music.") ? "music.youtube.com" : "www.youtube.com";
        return `https://${host}/watch?v=${encodeURIComponent(v)}`;
      }
      const mShort = u.pathname.match(/^\/(?:shorts|live|embed)\/([A-Za-z0-9_-]{6,})/);
      if (mShort && u.hostname.endsWith("youtube.com")) {
        return `https://www.youtube.com/watch?v=${encodeURIComponent(mShort[1])}`;
      }
      if (u.hostname === "youtu.be" && u.pathname.length > 1) {
        return u.href.split("&")[0];
      }
      return isHttpUrl(u.href) ? u.href : "";
    } catch (_err) {
      return "";
    }
  }

  function bestStreamingTitle() {
    const ytmTitle = document.querySelector("ytmusic-player-bar .title");
    if (ytmTitle && ytmTitle.textContent && ytmTitle.textContent.trim()) {
      return ytmTitle.textContent.trim();
    }
    const ytTitle = document.querySelector(
      "ytd-watch-metadata h1, h1.ytd-video-primary-info-renderer"
    );
    if (ytTitle && ytTitle.textContent && ytTitle.textContent.trim()) {
      return ytTitle.textContent.trim();
    }
    if (typeof navigator !== "undefined" && navigator.mediaSession && navigator.mediaSession.metadata) {
      const msTitle = navigator.mediaSession.metadata.title;
      if (msTitle && String(msTitle).trim()) {
        return String(msTitle).trim();
      }
    }
    return (
      (document.title || "").replace(/\s*-\s*YouTube(\s+Music)?$/i, "").trim() ||
      document.title ||
      ""
    );
  }

  function resolveStreamingItemUrl(activeEl) {
    const pageUrl = location.href;
    let host = "";
    try {
      host = new URL(pageUrl).hostname.toLowerCase();
    } catch (_err) {
      host = "";
    }

    // 1. YouTube Music: grab exact playing track URL from the bottom player bar (never bare homepage!)
    if (host.includes("music.youtube.com")) {
      const barLink = document.querySelector(
        'ytmusic-player-bar a[href*="watch?v="], ytmusic-player-bar .title a[href]'
      );
      if (barLink) {
        const cleaned = cleanYouTubeWatchUrl(barLink.getAttribute("href") || barLink.href || "");
        if (cleaned) return cleaned;
      }
      if (isSpecificWatchUrl(pageUrl)) {
        return cleanYouTubeWatchUrl(pageUrl) || pageUrl;
      }
      return "";
    }

    // 2. YouTube: handle watch/shorts/miniplayer/home inline preview
    if (host.endsWith("youtube.com") || host === "youtu.be") {
      if (isSpecificWatchUrl(pageUrl)) {
        return cleanYouTubeWatchUrl(pageUrl) || pageUrl;
      }
      const miniLink = document.querySelector('ytd-miniplayer a[href*="watch?v="]');
      if (miniLink) {
        const cleaned = cleanYouTubeWatchUrl(miniLink.getAttribute("href") || miniLink.href || "");
        if (cleaned) return cleaned;
      }
      if (activeEl) {
        const card = activeEl.closest(
          "ytd-rich-item-renderer, ytd-video-renderer, ytd-compact-video-renderer, ytd-reel-video-renderer, #inline-preview-player"
        );
        if (card) {
          const scope = card.id === "inline-preview-player" ? card.parentElement || card : card;
          const a = scope.querySelector('a[href*="/watch?v="], a[href*="/shorts/"]');
          if (a) {
            const cleaned = cleanYouTubeWatchUrl(a.getAttribute("href") || a.href || "");
            if (cleaned) return cleaned;
          }
        }
      }
      const previewLink = document.querySelector(
        '#inline-preview-player a[href*="/watch?v="], ytd-reel-video-renderer[is-active] a[href*="/shorts/"]'
      );
      if (previewLink) {
        const cleaned = cleanYouTubeWatchUrl(previewLink.getAttribute("href") || previewLink.href || "");
        if (cleaned) return cleaned;
      }
      return "";
    }

    // 3. X / Twitter: walk up from playing <video> to its tweet <article> status permalink
    if (host.endsWith("x.com") || host.endsWith("twitter.com")) {
      if (isSpecificWatchUrl(pageUrl)) return pageUrl;
      if (activeEl) {
        const article = activeEl.closest("article");
        if (article) {
          const link = article.querySelector('a[href*="/status/"]');
          if (link) {
            const abs = absoluteHttpUrl(link.getAttribute("href") || link.href || "");
            if (abs) return abs.replace(/\/photo\/\d+.*|\/video\/\d+.*/, "");
          }
        }
      }
      return "";
    }

    // 4. Reddit: walk up to shreddit-post / post container permalink
    if (host.endsWith("reddit.com")) {
      if (isSpecificWatchUrl(pageUrl)) return pageUrl;
      if (activeEl) {
        const post = activeEl.closest('shreddit-post, [data-testid="post-container"], article');
        if (post) {
          const attr = post.getAttribute && (post.getAttribute("permalink") || post.getAttribute("content-href"));
          if (attr) {
            const abs = absoluteHttpUrl(attr);
            if (abs && /\/comments\//.test(abs)) return abs;
          }
          const link = post.querySelector('a[href*="/comments/"]');
          if (link) {
            const abs = absoluteHttpUrl(link.getAttribute("href") || link.href || "");
            if (abs) return abs;
          }
        }
      }
      return "";
    }

    // 5. Instagram: reel/post link inside enclosing article
    if (host.endsWith("instagram.com")) {
      if (isSpecificWatchUrl(pageUrl)) return pageUrl;
      if (activeEl) {
        const card = activeEl.closest("article") || activeEl.parentElement;
        if (card) {
          const link = card.querySelector('a[href*="/reel/"], a[href*="/p/"], a[href*="/tv/"]');
          if (link) {
            const abs = absoluteHttpUrl(link.getAttribute("href") || link.href || "");
            if (abs) return abs;
          }
        }
      }
      return "";
    }

    // 6. TikTok: video permalink
    if (host.endsWith("tiktok.com")) {
      if (isSpecificWatchUrl(pageUrl)) return pageUrl;
      if (activeEl) {
        const card = activeEl.closest('[data-e2e*="recommend"], article, div');
        const link = card && card.querySelector && card.querySelector('a[href*="/video/"]');
        if (link) {
          const abs = absoluteHttpUrl(link.getAttribute("href") || link.href || "");
          if (abs) return abs;
        }
      }
      return "";
    }

    // 7. Other streaming sites: direct non-blob media src or specific watch URL only
    if (activeEl) {
      const direct = mediaElementSrc(activeEl);
      if (direct) return direct;
    }
    return isSpecificWatchUrl(pageUrl) ? pageUrl : "";
  }

  function findResourceStreamUrl(preferKind) {
    // Inspect PerformanceResourceTiming entries for MSE/HLS/DASH/MP4/MP3 streams (zero extra perms!)
    if (typeof performance === "undefined" || !performance.getEntriesByType) return "";
    let entries = [];
    try {
      entries = performance.getEntriesByType("resource") || [];
    } catch (_err) {
      return "";
    }

    const manifests = [];
    const directAudio = [];
    const directVideo = [];
    for (let i = entries.length - 1; i >= 0; i--) {
      const name = entries[i] && entries[i].name;
      if (!isHttpUrl(name)) continue;
      if (IGNORE_SEGMENT_RE.test(name)) continue;
      if (!DIRECT_MEDIA_RES_RE.test(name)) continue;
      const lower = name.toLowerCase();
      if (/\.(?:m3u8|mpd)(?:$|[?#])/.test(lower)) {
        // Prefer master playlists over individual bitrate chunks
        if (/master|playlist|index|manifest/.test(lower)) {
          manifests.unshift(name);
        } else {
          manifests.push(name);
        }
      } else if (/\.(?:mp3|m4a|ogg|opus|flac|wav)(?:$|[?#])/.test(lower)) {
        directAudio.push(name);
      } else {
        directVideo.push(name);
      }
    }

    if (preferKind === "AUDIO" && directAudio.length > 0) return directAudio[0];
    if (manifests.length > 0) return manifests[0];
    if (preferKind === "VIDEO" && directVideo.length > 0) return directVideo[0];
    if (directVideo.length > 0) return directVideo[0];
    if (directAudio.length > 0) return directAudio[0];
    return "";
  }

  function findOgMediaUrl() {
    const selectors = [
      'meta[property="og:video:secure_url"]',
      'meta[property="og:video:url"]',
      'meta[property="og:video"]',
      'meta[property="og:audio:secure_url"]',
      'meta[property="og:audio"]'
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      const val = el && el.getAttribute("content");
      if (val && isHttpUrl(val)) {
        return {
          url: val.trim(),
          kind: sel.includes("audio") ? "AUDIO" : "VIDEO"
        };
      }
    }
    return null;
  }

  function detectPlayingMedia() {
    const pageUrl = location.href;
    const streaming = isStreamingHost(pageUrl);
    const videos = Array.from(document.querySelectorAll("video"));
    const audios = Array.from(document.querySelectorAll("audio"));

    const playingVideo = videos.find((v) => !v.paused && !v.ended && v.readyState >= 1);
    const playingAudio = audios.find((a) => !a.paused && !a.ended && a.readyState >= 1);
    const activeEl = playingVideo || playingAudio || null;

    // 1. Streaming sites: resolve the REAL track/video/post permalink (never bare homepage!)
    if (streaming && activeEl) {
      const itemUrl = resolveStreamingItemUrl(activeEl);
      if (itemUrl) {
        const isMusic = /music\.youtube\.com|soundcloud\.com/i.test(pageUrl);
        return {
          found: true,
          playing: true,
          kind: playingAudio || isMusic ? "AUDIO" : "VIDEO",
          url: itemUrl,
          title: bestStreamingTitle(),
          referer: pageUrl,
          source: "stream"
        };
      }
    }

    // 2. Actively playing direct HTML5 <video> / <audio> with real http(s) src
    if (playingVideo) {
      const src = mediaElementSrc(playingVideo);
      if (src) {
        return {
          found: true,
          playing: true,
          kind: "VIDEO",
          url: src,
          title: bestStreamingTitle() || "Playing Video",
          referer: pageUrl,
          source: "video"
        };
      }
      // MSE blob: player -> hunt down the real .m3u8 / .mpd / .mp4 stream URL!
      const streamUrl = findResourceStreamUrl("VIDEO");
      if (streamUrl) {
        return {
          found: true,
          playing: true,
          kind: "VIDEO",
          url: streamUrl,
          title: bestStreamingTitle() || "Playing Stream",
          referer: pageUrl,
          source: "network-stream"
        };
      }
    }

    if (playingAudio) {
      const src = mediaElementSrc(playingAudio);
      if (src) {
        return {
          found: true,
          playing: true,
          kind: "AUDIO",
          url: src,
          title: bestStreamingTitle() || "Playing Audio",
          referer: pageUrl,
          source: "audio"
        };
      }
      const streamUrl = findResourceStreamUrl("AUDIO");
      if (streamUrl) {
        return {
          found: true,
          playing: true,
          kind: "AUDIO",
          url: streamUrl,
          title: bestStreamingTitle() || "Playing Audio Stream",
          referer: pageUrl,
          source: "network-stream"
        };
      }
    }

    // 3. Paused / ready media on specific streaming watch pages (or YTM player bar)
    if (streaming && (videos.length > 0 || audios.length > 0 || /music\.youtube\.com/i.test(pageUrl))) {
      const itemUrl = resolveStreamingItemUrl(videos[0] || audios[0] || null);
      if (itemUrl) {
        const isMusic = /music\.youtube\.com|soundcloud\.com/i.test(pageUrl);
        return {
          found: true,
          playing: false,
          kind: isMusic ? "AUDIO" : "VIDEO",
          url: itemUrl,
          title: bestStreamingTitle(),
          referer: pageUrl,
          source: "stream"
        };
      }
    }

    // 4. Paused direct HTML5 <video> / <audio> with real http(s) src
    for (const v of videos) {
      const src = mediaElementSrc(v);
      if (src) {
        return {
          found: true,
          playing: false,
          kind: "VIDEO",
          url: src,
          title: bestStreamingTitle() || "Video on page",
          referer: pageUrl,
          source: "video"
        };
      }
    }
    for (const a of audios) {
      const src = mediaElementSrc(a);
      if (src) {
        return {
          found: true,
          playing: false,
          kind: "AUDIO",
          url: src,
          title: bestStreamingTitle() || "Audio on page",
          referer: pageUrl,
          source: "audio"
        };
      }
    }

    // 5. Fallback for non-streaming blob: players with detected HLS/DASH/MP4 network resources
    if (!streaming && (videos.length > 0 || audios.length > 0)) {
      const streamUrl = findResourceStreamUrl(videos.length > 0 ? "VIDEO" : "AUDIO");
      if (streamUrl) {
        return {
          found: true,
          playing: Boolean(activeEl),
          kind: /\.(?:mp3|m4a|ogg|opus|flac|wav)(?:$|[?#])/i.test(streamUrl) ? "AUDIO" : "VIDEO",
          url: streamUrl,
          title: bestStreamingTitle() || "Detected Stream",
          referer: pageUrl,
          source: "network-stream"
        };
      }
      const og = findOgMediaUrl();
      if (og) {
        return {
          found: true,
          playing: false,
          kind: og.kind,
          url: og.url,
          title: bestStreamingTitle() || "Embedded Media",
          referer: pageUrl,
          source: "og"
        };
      }
    }

    return { found: false, playing: false, kind: "", url: "", title: "", referer: pageUrl };
  }

  // Expose helper so popup.js can safely query all frames via scripting API if needed
  window.__TIDM_DETECT_PLAYING__ = detectPlayingMedia;

  // Track exact right-clicked element (piercing transparent click overlays!)
  document.addEventListener(
    "contextmenu",
    (event) => {
      let imageUrl = "";
      let videoUrl = "";
      let audioUrl = "";
      let linkUrl = "";

      let stack = [];
      try {
        stack = document.elementsFromPoint(event.clientX, event.clientY) || [];
      } catch (_err) {
        stack = [];
      }
      if (event.target && !stack.includes(event.target)) {
        stack.unshift(event.target);
      }

      const imageCandidates = [];
      for (const node of stack) {
        if (!node || node.nodeType !== 1) continue;
        const tag = (node.tagName || "").toUpperCase();
        if (tag === "IMG") {
          const best = bestImageSrc(node);
          const rawSrc = absoluteHttpUrl(node.src || "");
          const curSrc = absoluteHttpUrl(node.currentSrc || "");
          if (best) imageCandidates.push(best);
          if (rawSrc && rawSrc !== best) imageCandidates.push(rawSrc);
          if (curSrc && curSrc !== best) imageCandidates.push(curSrc);
          if (!imageUrl && best) imageUrl = best;
        }
        if (tag === "PICTURE") {
          const pImg = bestImageSrc(node.querySelector("img"));
          if (pImg) {
            imageCandidates.push(pImg);
            if (!imageUrl) imageUrl = pImg;
          }
        }
        if (!videoUrl && tag === "VIDEO") {
          videoUrl = mediaElementSrc(node);
        }
        if (!audioUrl && tag === "AUDIO") {
          audioUrl = mediaElementSrc(node);
        }
        if (!linkUrl && tag === "A" && node.href && isHttpUrl(node.href)) {
          linkUrl = node.href;
          try {
            const u = new URL(node.href);
            if (/^(?:www\.)?google\.[a-z.]+$/i.test(u.hostname) && u.pathname === "/imgres") {
              const imgParam = u.searchParams.get("imgurl") || "";
              if (isHttpUrl(imgParam)) imageCandidates.push(imgParam);
            }
          } catch (_err) {
            // Ignore malformed link
          }
        }
        if (!imageUrl) {
          const bg = cssBgImageUrl(node);
          if (bg) {
            imageCandidates.push(bg);
            imageUrl = bg;
          }
        }
      }

      lastContext = {
        imageUrl,
        videoUrl,
        audioUrl,
        linkUrl,
        timestamp: Date.now()
      };

      if (imageCandidates.length > 0 && chrome.runtime && chrome.runtime.sendMessage) {
        try {
          chrome.runtime.sendMessage(
            {
              type: "TIDM_MARK_IMAGE_CONTEXT",
              url: imageCandidates[0],
              urls: Array.from(new Set(imageCandidates)),
              pageUrl: location.href
            },
            () => {
              void chrome.runtime.lastError;
            }
          );
        } catch (_err) {
          // Ignore if extension reloaded
        }
      }
    },
    true
  );

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg) return;
    if (msg.type === "TIDM_GET_MEDIA_INFO") {
      const playing = detectPlayingMedia();
      const fresh = Date.now() - lastContext.timestamp < 30000;
      sendResponse({
        pageUrl: location.href,
        mediaUrl: playing.found ? playing.url : "",
        context: fresh
          ? lastContext
          : { imageUrl: "", videoUrl: "", audioUrl: "", linkUrl: "", timestamp: 0 },
        title: document.title || "",
        referer: location.href,
        userAgent: navigator.userAgent || ""
      });
      return;
    }
    if (msg.type === "TIDM_GET_PLAYING_MEDIA") {
      sendResponse(detectPlayingMedia());
    }
  });
})();
