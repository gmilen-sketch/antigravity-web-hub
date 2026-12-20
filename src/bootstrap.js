(function() {
  window.__APP_CONFIG__ = {
    productName: 'antigravity',
    csrfToken: 'antigravity_secret_csrf_token_12345',
    appVersion: '2.42.0',
    hubVersion: '3.12.0',
    releaseChannel: 'stable',
    devMode: false,
    nativeExecution: true
  };

  // Descriptive manifest metadata for the installed plugin bundle (never used to mock RPCs)
  window.__AGW_PLUGIN_CATALOG__ = {
    pluginId: 'antigravity-enterprise-autonomy',
    version: '3.12.0',
    rules: ['AGENTS.md', 'GEMINI.md', 'no-bullshit.md'],
    mcpServers: [
      { serverName: 'knowledge_graph' },
      { serverName: 'autonomy_engine' },
      { serverName: 'diagram_renderer' },
      { serverName: 'browser_cdp' },
      { serverName: 'cloud_telemetry' },
      { serverName: 'workspace_docs' },
      { serverName: 'deep_research' },
      { serverName: 'google_workspace' }
    ],
    skills: [
      'antigravity-web-builder',
      'black-hat-analysis',
      'diagram-renderer',
      'finops-focus-auditor',
      'first-principles-brainstormer',
      'golden-ab-testing',
      'idea-evaluator',
      'issue-tracker-manager',
      'migration-center-architect',
      'open-deep-researcher',
      'p0-quality-first-engine',
      'p1-quality-first-engine',
      'parallel-task-orchestrator',
      'playwright-agent-browser',
      'self-grill',
      'six-hats-evaluator',
      'universal-solution-architect',
      'universal-task-sync',
      'workspace-docs-publisher',
      'workspace-slides-generator'
    ]
  };

  var defaultModelEnum = 1466;

  try {
    document.cookie = 'csrfToken=antigravity_secret_csrf_token_12345; Path=/; SameSite=Lax';
    localStorage.setItem('antigravityOnboarding', 'true');
    localStorage.setItem('antigravityUnifiedStateSync.onboarding', 'true');
    localStorage.setItem('antigravity.isLoggedIn', 'true');
    localStorage.setItem('hasAuthToken', 'true');
    localStorage.setItem('isAuthenticated', 'true');

    // One-time catalog migration to v3.10.1 Core 2.36.0 effort variants (default: Gemini 4 Neon Medium = 1466)
    if (!localStorage.getItem('antigravity_gemini_catalog_v3101_efforts')) {
      var prev = localStorage.getItem('antigravity_selected_model');
      if (prev === '354') {
        localStorage.setItem('antigravity_selected_model', '1418');
      } else if (prev === '352' || prev === '348') {
        localStorage.setItem('antigravity_selected_model', '1319');
      } else if (prev === '330' || prev === '1198') {
        localStorage.setItem('antigravity_selected_model', '1362');
      } else if (!prev) {
        localStorage.setItem('antigravity_selected_model', String(defaultModelEnum));
      }
      localStorage.setItem('antigravity_gemini_catalog_v3101_efforts', 'true');
    } else if (!localStorage.getItem('antigravity_selected_model')) {
      localStorage.setItem('antigravity_selected_model', String(defaultModelEnum));
    }
  } catch (e) {}

  var defaultItems = {
    'antigravityOnboarding': 'true',
    'antigravityUnifiedStateSync.onboarding': 'true',
    'antigravity.isLoggedIn': 'true',
    'hasAuthToken': 'true',
    'isAuthenticated': 'true',
    'antigravity_selected_model': String(defaultModelEnum),
    'selectedWorkspaceUri': 'file:///mnt/data/projects',
    'lastOpenedWorkspace': 'file:///mnt/data/projects'
  };

  var listeners = new Set();

  // 16 canonical Core 2.36.0 GA Gemini variants (+ passive lookup for optional ENABLE_3P_MODELS Claude slots)
  var revMap = {
    1465: 'Gemini 4 Neon (Low)',
    1466: 'Gemini 4 Neon (Medium)',
    1467: 'Gemini 4 Neon (High)',
    1463: 'Gemini 4 Hydrogen (Low)',
    1462: 'Gemini 4 Hydrogen (Medium)',
    1461: 'Gemini 4 Hydrogen (High)',
    1419: 'Gemini 4 Argon (Low)',
    1418: 'Gemini 4 Argon (Medium)',
    1417: 'Gemini 4 Argon (High)',
    1438: 'Gemini 4 Carbon (Low)',
    1437: 'Gemini 4 Carbon (Medium)',
    1427: 'Gemini 4 Carbon (High)',
    1320: 'Gemini 3.8 Flash (Low)',
    1319: 'Gemini 3.8 Flash (Medium)',
    1318: 'Gemini 3.8 Flash (High)',
    1362: 'Gemini 3.5 Flash Lite',
    290: 'Claude Opus 5.5 (Vertex AI)',
    333: 'Claude Sonnet 5.5 (Vertex AI)',
    340: 'Claude Fable 5 (Next-Gen)'
  };

  var slugMap = {
    1465: 'gemini-4-neon-low',
    1466: 'gemini-4-neon-medium',
    1467: 'gemini-4-neon-high',
    1463: 'gemini-4-hydrogen-low',
    1462: 'gemini-4-hydrogen-medium',
    1461: 'gemini-4-hydrogen-high',
    1419: 'gemini-4-argon-low',
    1418: 'gemini-4-argon-medium',
    1417: 'gemini-4-argon-high',
    1438: 'gemini-4-carbon-low',
    1437: 'gemini-4-carbon-medium',
    1427: 'gemini-4-carbon-high',
    1320: 'gemini-3.8-flash-low',
    1319: 'gemini-3.8-flash-medium',
    1318: 'gemini-3.8-flash-high',
    1362: 'gemini-3.5-flash-lite',
    290: 'claude-opus-5-5',
    333: 'claude-sonnet-5-5',
    340: 'claude-fable-5'
  };

  var modelMetaMap = {
    1465: { vertexModel: 'gemini-4-neon', level: 'LOW' },
    1466: { vertexModel: 'gemini-4-neon', level: 'MEDIUM' },
    1467: { vertexModel: 'gemini-4-neon', level: 'HIGH' },
    1463: { vertexModel: 'gemini-4-hydrogen', level: 'LOW' },
    1462: { vertexModel: 'gemini-4-hydrogen', level: 'MEDIUM' },
    1461: { vertexModel: 'gemini-4-hydrogen', level: 'HIGH' },
    1419: { vertexModel: 'gemini-4-argon', level: 'LOW' },
    1418: { vertexModel: 'gemini-4-argon', level: 'MEDIUM' },
    1417: { vertexModel: 'gemini-4-argon', level: 'HIGH' },
    1438: { vertexModel: 'gemini-4-carbon', level: 'LOW' },
    1437: { vertexModel: 'gemini-4-carbon', level: 'MEDIUM' },
    1427: { vertexModel: 'gemini-4-carbon', level: 'HIGH' },
    1320: { vertexModel: 'gemini-3.8-flash', level: 'LOW' },
    1319: { vertexModel: 'gemini-3.8-flash', level: 'MEDIUM' },
    1318: { vertexModel: 'gemini-3.8-flash', level: 'HIGH' },
    1362: { vertexModel: 'gemini-3.5-flash-lite', level: '' },
    290: { vertexModel: 'claude-opus-5-5', level: '' },
    333: { vertexModel: 'claude-sonnet-5-5', level: '' },
    340: { vertexModel: 'claude-fable-5', level: '' }
  };

  var modelMap = {
    // Gemini 4 Neon
    'Gemini 4 Neon (Low)': { name: 'Gemini 4 Neon (Low)', enumVal: 1465 },
    'Gemini 4 Neon Low': { name: 'Gemini 4 Neon (Low)', enumVal: 1465 },
    'Gemini 4 Neon (Medium)': { name: 'Gemini 4 Neon (Medium)', enumVal: 1466 },
    'Gemini 4 Neon Medium': { name: 'Gemini 4 Neon (Medium)', enumVal: 1466 },
    'Gemini 4 Neon (High)': { name: 'Gemini 4 Neon (High)', enumVal: 1467 },
    'Gemini 4 Neon High': { name: 'Gemini 4 Neon (High)', enumVal: 1467 },
    'Gemini 4 Neon': { name: 'Gemini 4 Neon (Medium)', enumVal: 1466 },

    // Gemini 4 Hydrogen
    'Gemini 4 Hydrogen (Low)': { name: 'Gemini 4 Hydrogen (Low)', enumVal: 1463 },
    'Gemini 4 Hydrogen Low': { name: 'Gemini 4 Hydrogen (Low)', enumVal: 1463 },
    'Gemini 4 Hydrogen (Medium)': { name: 'Gemini 4 Hydrogen (Medium)', enumVal: 1462 },
    'Gemini 4 Hydrogen Medium': { name: 'Gemini 4 Hydrogen (Medium)', enumVal: 1462 },
    'Gemini 4 Hydrogen (High)': { name: 'Gemini 4 Hydrogen (High)', enumVal: 1461 },
    'Gemini 4 Hydrogen High': { name: 'Gemini 4 Hydrogen (High)', enumVal: 1461 },
    'Gemini 4 Hydrogen': { name: 'Gemini 4 Hydrogen (Medium)', enumVal: 1462 },

    // Gemini 4 Argon
    'Gemini 4 Argon (Low)': { name: 'Gemini 4 Argon (Low)', enumVal: 1419 },
    'Gemini 4 Argon Low': { name: 'Gemini 4 Argon (Low)', enumVal: 1419 },
    'Gemini 4 Argon (Medium)': { name: 'Gemini 4 Argon (Medium)', enumVal: 1418 },
    'Gemini 4 Argon Medium': { name: 'Gemini 4 Argon (Medium)', enumVal: 1418 },
    'Gemini 4 Argon (High)': { name: 'Gemini 4 Argon (High)', enumVal: 1417 },
    'Gemini 4 Argon High': { name: 'Gemini 4 Argon (High)', enumVal: 1417 },
    'Gemini 4 Argon': { name: 'Gemini 4 Argon (Medium)', enumVal: 1418 },
    'Aragon': { name: 'Gemini 4 Argon (Medium)', enumVal: 1418 },

    // Gemini 4 Carbon
    'Gemini 4 Carbon (Low)': { name: 'Gemini 4 Carbon (Low)', enumVal: 1438 },
    'Gemini 4 Carbon Low': { name: 'Gemini 4 Carbon (Low)', enumVal: 1438 },
    'Gemini 4 Carbon (Medium)': { name: 'Gemini 4 Carbon (Medium)', enumVal: 1437 },
    'Gemini 4 Carbon Medium': { name: 'Gemini 4 Carbon (Medium)', enumVal: 1437 },
    'Gemini 4 Carbon (High)': { name: 'Gemini 4 Carbon (High)', enumVal: 1427 },
    'Gemini 4 Carbon High': { name: 'Gemini 4 Carbon (High)', enumVal: 1427 },
    'Gemini 4 Carbon': { name: 'Gemini 4 Carbon (Medium)', enumVal: 1437 },

    // Gemini 3.8 Flash
    'Gemini 3.8 Flash (Low)': { name: 'Gemini 3.8 Flash (Low)', enumVal: 1320 },
    'Gemini 3.8 Flash Low': { name: 'Gemini 3.8 Flash (Low)', enumVal: 1320 },
    'Gemini 3.8 Flash (Medium)': { name: 'Gemini 3.8 Flash (Medium)', enumVal: 1319 },
    'Gemini 3.8 Flash Medium': { name: 'Gemini 3.8 Flash (Medium)', enumVal: 1319 },
    'Gemini 3.8 Flash (High)': { name: 'Gemini 3.8 Flash (High)', enumVal: 1318 },
    'Gemini 3.8 Flash High': { name: 'Gemini 3.8 Flash (High)', enumVal: 1318 },
    'Gemini 3.8 Flash': { name: 'Gemini 3.8 Flash (Medium)', enumVal: 1319 },

    // Gemini 3.5 Flash Lite (Core 2.36.0 CRC32 custom gateway slot 1362 / MODEL_PLACEHOLDER_M362)
    'Gemini 3.5 Flash Lite': { name: 'Gemini 3.5 Flash Lite', enumVal: 1362 },

    // Optional 3P Vertex AI Claude models (shown only when ENABLE_3P_MODELS=true)
    'Claude Opus 5.5 (Vertex AI)': { name: 'Claude Opus 5.5 (Vertex AI)', enumVal: 290 },
    'Claude Sonnet 5.5 (Vertex AI)': { name: 'Claude Sonnet 5.5 (Vertex AI)', enumVal: 333 },
    'Claude Fable 5 (Next-Gen)': { name: 'Claude Fable 5 (Next-Gen)', enumVal: 340 }
  };

  function normalizeModelEnum(val) {
    if (val === null || val === undefined || val === '') return null;
    if (typeof val === 'number') {
      if (val === 354) return 1418;
      if (val === 352 || val === 348) return 1319;
      if (val === 330 || val === 1198) return 1362;
      if (revMap[val]) return val;
    }
    if (typeof val === 'object') {
      var inner = (val.choice && val.choice.value) || val.model || val.value;
      if (inner !== undefined) return normalizeModelEnum(inner);
      return null;
    }
    var s = String(val).trim();
    var su = s.toUpperCase();

    // Map legacy numeric enum strings
    if (su === '354') return 1418;
    if (su === '352' || su === '348') return 1319;
    if (su === '330' || su === '1198') return 1362;

    // Map MODEL_PLACEHOLDER_M<n> -> 1000 + n (plus legacy M50/M198 -> 1362, M71..M73 -> 1319)
    var placeholderMatch = su.match(/^MODEL_PLACEHOLDER_M(\d+)$/);
    if (placeholderMatch) {
      var n = parseInt(placeholderMatch[1], 10);
      if (n === 50 || n === 198 || n === 362) return 1362;
      if (n === 71 || n === 72 || n === 73) return 1319;
      var enumFromM = 1000 + n;
      if (revMap[enumFromM]) return enumFromM;
    }

    var asInt = parseInt(s, 10);
    if (!isNaN(asInt) && String(asInt) === s) {
      if (asInt === 354) return 1418;
      if (asInt === 352 || asInt === 348) return 1319;
      if (asInt === 330 || asInt === 1198) return 1362;
      if (revMap[asInt]) return asInt;
    }

    // Direct match against modelMap
    if (modelMap[s]) {
      return modelMap[s].enumVal;
    }

    // Check slug matches
    var sl = s.toLowerCase();
    for (var enumKey in slugMap) {
      if (sl === slugMap[enumKey]) {
        return parseInt(enumKey, 10);
      }
    }

    // Exact/substring matching in modelMap (longest keys matched first to preserve effort suffixes)
    var mapKeys = Object.keys(modelMap).sort(function(a, b) { return b.length - a.length; });
    for (var i = 0; i < mapKeys.length; i++) {
      var key = mapKeys[i];
      if (s === key || s.indexOf(key) !== -1) {
        return modelMap[key].enumVal;
      }
    }

    return null;
  }

  var lastSyncedModelEnum = null;

  function syncActiveModelToGateway(enumVal) {
    if (!enumVal || !revMap[enumVal]) return;
    if (lastSyncedModelEnum === enumVal) return;
    lastSyncedModelEnum = enumVal;

    var meta = modelMetaMap[enumVal] || { vertexModel: 'gemini-4-neon', level: 'MEDIUM' };
    var payload = {
      modelEnum: enumVal,
      modelId: slugMap[enumVal] || 'gemini-4-neon-medium',
      model: meta.vertexModel,
      thinkingLevel: meta.level
    };

    try {
      var fn = window._origNativeFetch || window.fetch;
      fn('/api/active-model', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).catch(function() {});
    } catch (e) {}
  }

  var initialSavedModel = normalizeModelEnum(localStorage.getItem('antigravity_selected_model')) || defaultModelEnum;
  var currentSelectedModel = initialSavedModel;
  try {
    localStorage.setItem('antigravity_selected_model', String(currentSelectedModel));
  } catch (e) {}

  window.__selectAntigravityModel = function(keyOrName) {
    var enumVal = normalizeModelEnum(keyOrName);
    if (enumVal && revMap[enumVal]) {
      var matchedName = revMap[enumVal];
      currentSelectedModel = enumVal;
      try { localStorage.setItem('antigravity_selected_model', String(enumVal)); } catch (err) {}
      syncActiveModelToGateway(enumVal);
      return { name: matchedName, enumVal: enumVal };
    }
    return null;
  };

  // Click interceptor for model selection menus (passive sync only; never overwrites React DOM)
  document.addEventListener('click', function(e) {
    var target = e.target;
    if (!target || !target.closest) return;
    if (target.closest('[data-testid="model-selector-trigger"]')) return;
    var menuItem = target.closest('[data-testid="model-selector-item"], [data-model-label]');
    if (!menuItem) {
      var inMenu = target.closest('[data-testid="model-selector-panel"], [role="menu"]');
      if (inMenu) {
        menuItem = target.closest('[role="menuitem"], [role="option"]');
      }
    }
    if (!menuItem) return;
    var rawLabel = menuItem.getAttribute('data-model-label') || ((menuItem.innerText || menuItem.textContent || '').split('\n')[0] || '').trim();
    if (!rawLabel || rawLabel === 'View Usage' || rawLabel === 'Model') return;
    window.__selectAntigravityModel(rawLabel);
  }, true);

  // Passive MutationObserver watching [data-testid="model-selector-trigger"] for data-model-label or aria-label
  function handleTriggerMutation(triggerEl) {
    if (!triggerEl) return;
    var rawLabel = triggerEl.getAttribute('data-model-label') || triggerEl.getAttribute('aria-label') || '';
    if (!rawLabel) return;

    var cleanLabel = rawLabel.replace(/^Select model,\s*current:\s*/i, '').trim();
    var enumVal = normalizeModelEnum(cleanLabel) || normalizeModelEnum(rawLabel);
    if (enumVal && revMap[enumVal]) {
      currentSelectedModel = enumVal;
      try {
        localStorage.setItem('antigravity_selected_model', String(enumVal));
      } catch (err) {}
      syncActiveModelToGateway(enumVal);
    }
  }

  function setupModelSelectorObserver() {
    var triggerObserver = new MutationObserver(function(mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === 'attributes') {
          handleTriggerMutation(m.target);
        }
      }
    });

    function attachToTrigger() {
      var trigger = document.querySelector('[data-testid="model-selector-trigger"]');
      if (trigger) {
        handleTriggerMutation(trigger);
        triggerObserver.observe(trigger, {
          attributes: true,
          attributeFilter: ['data-model-label', 'aria-label']
        });
        return true;
      }
      return false;
    }

    if (!attachToTrigger()) {
      var bodyObserver = new MutationObserver(function() {
        if (attachToTrigger()) {
          bodyObserver.disconnect();
        }
      });
      if (document.body) {
        bodyObserver.observe(document.body, { childList: true, subtree: true });
      } else {
        document.addEventListener('DOMContentLoaded', function() {
          if (!attachToTrigger() && document.body) {
            bodyObserver.observe(document.body, { childList: true, subtree: true });
          }
        });
      }
    }
  }

  try {
    setupModelSelectorObserver();
  } catch (e) {}

  window.nativeStorage = {
    getItems: async function(keys) {
      var res = {};
      var targetKeys = (!keys || !Array.isArray(keys) || keys.length === 0) ? Object.keys(defaultItems) : keys;
      for (var i = 0; i < targetKeys.length; i++) {
        var k = targetKeys[i];
        var val = null;
        try { val = localStorage.getItem(k); } catch (e) {}
        res[k] = val !== null ? val : (defaultItems[k] !== undefined ? defaultItems[k] : null);
      }
      return Object.assign({}, res, { items: res });
    },
    updateItems: async function(items) {
      if (items && typeof items === 'object') {
        for (var k in items) {
          try { localStorage.setItem(k, items[k]); } catch (e) {}
        }
        listeners.forEach(function(cb) { try { cb(items); } catch (e) {} });
      }
      return {};
    },
    getItem: async function(key) {
      try {
        var v = localStorage.getItem(key);
        if (v !== null) return v;
      } catch (e) {}
      return defaultItems[key] !== undefined ? defaultItems[key] : null;
    },
    setItem: async function(key, val) {
      try { localStorage.setItem(key, val); } catch (e) {}
      var patch = {};
      patch[key] = val;
      listeners.forEach(function(cb) { try { cb(patch); } catch (e) {} });
      return {};
    },
    removeItem: async function(key) {
      try { localStorage.removeItem(key); } catch (e) {}
      return {};
    },
    onChanged: function(cb) {
      if (typeof cb === 'function') listeners.add(cb);
      return function() { listeners.delete(cb); };
    }
  };

  window.electronNative = {
    getZoomLevel: async function() { return 0; },
    setZoomLevel: async function() { return 0; },
    openExternal: async function(url) { window.open(url, '_blank', 'noopener,noreferrer'); },
    getPlatform: function() { return 'linux'; }
  };

  function encodeGrpcFrame(obj) {
    var payload = new TextEncoder().encode(JSON.stringify(obj));
    var trailer = new TextEncoder().encode('grpc-status: 0\r\n');
    var out = new Uint8Array(5 + payload.length + 5 + trailer.length);
    out[0] = 0x00;
    new DataView(out.buffer).setUint32(1, payload.length, false);
    out.set(payload, 5);
    var tOff = 5 + payload.length;
    out[tOff] = 0x80;
    new DataView(out.buffer).setUint32(tOff + 1, trailer.length, false);
    out.set(trailer, tOff + 5);
    return new Response(out, {
      status: 200,
      headers: { 'Content-Type': 'application/grpc-web+json' }
    });
  }

  function encodeGrpcKeepOpenStream(initialObj) {
    var payload = new TextEncoder().encode(JSON.stringify(initialObj));
    var frame = new Uint8Array(5 + payload.length);
    frame[0] = 0x00;
    new DataView(frame.buffer).setUint32(1, payload.length, false);
    frame.set(payload, 5);
    var stream = new ReadableStream({
      start: function(controller) {
        controller.enqueue(frame);
      }
    });
    return new Response(stream, {
      status: 200,
      headers: { 'Content-Type': 'application/grpc-web+json' }
    });
  }

  if (!window._origNativeFetch) {
    window._origNativeFetch = window.fetch.bind(window);
    syncActiveModelToGateway(currentSelectedModel);

    // Pass 100% of cascade, streaming, tool, trajectory, MCP, plugin, skill, and rule RPCs straight to native :8081.
    // Only provide Electron-IPC hydration polyfills for desktop-only shell state when standalone :8081 omits them.
    window.fetch = async function() {
      var args = Array.prototype.slice.call(arguments);
      var url = typeof args[0] === 'string' ? args[0] : ((args[0] && args[0].url) || '');

      // Desktop Electron shell state stream required by root React mount ($5a.initialized) in standalone browser mode
      if (url.indexOf('JetboxSubscribeToState') !== -1 || url.indexOf('jetboxSubscribeToState') !== -1) {
        return encodeGrpcKeepOpenStream({
          appState: {
            agentOnboardingCompleted: 2,
            postOnboarding: { completedSteps: [1, 2, 3, 4] }
          },
          userConfig: {}
        });
      }

      if (url.indexOf('GetLocalUserInfo') !== -1 || url.indexOf('getLocalUserInfo') !== -1) {
        var origRes = await window._origNativeFetch.apply(this, args);
        if (origRes.ok) return origRes;
        return encodeGrpcFrame({
          username: 'enterprise_cloud_admin',
          homeDirUri: 'file:///mnt/data/projects'
        });
      }

      return window._origNativeFetch.apply(this, args);
    };
  }
})();
