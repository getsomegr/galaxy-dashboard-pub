/* Galaxy sound registry, defaults, gating, and persistence.
   Browser: window.GalaxySound. Node tests: module.exports. */
(function (root) {
  'use strict';

  const STORAGE_KEY = 'galaxy.soundSettings';
  const LEGACY_MUTE_KEY = 'galaxy.departureSound';
  const A10_ID = 'a10Warthog';
  const WARTHOG_TOOLTIP =
    'BRRRRT! The A-10\'s seven-barrel GAU-8 Avenger spits out 65 rounds per second. The cannon fires first, with impacts following after a brief projectile travel time.';

  /* Original quicker reveal, from before the entry burst / hits clips:
     homelab-dashboard 3fd1ed8012 dispatchArrivals stagger
     Math.max(.034, Math.min(.065, 2.15/maxApps)), no silent gap. */
  const DEFAULT_REVEAL_GAP = 0;
  const WARTHOG_REVEAL_GAP = 1.0;
  const WARTHOG_POP_STEP = 0.018;

  const SOUND_REGISTRY = [
    { id: A10_ID, name: 'A-10 Warthog', role: 'entry' },
    { id: 'entryBurst', name: 'Entry burst', parent: A10_ID },
    { id: 'appRevealHits', name: 'App reveal hits', parent: A10_ID },
    { id: 'departureWhoosh', name: 'Server departure whoosh' },
    { id: 'impactHit', name: 'Impact hit' },
    { id: 'wake', name: 'Galaxy wake' },
    { id: 'collapse', name: 'Galaxy collapse' },
    { id: 'hover', name: 'Black hole hover' },
    { id: 'outage', name: 'Outage dive' },
    { id: 'outageHit', name: 'Outage impact' },
    { id: 'recover', name: 'Recovery chime' },
    { id: 'select', name: 'App select' },
    { id: 'constellation', name: 'Constellation edge' },
    { id: 'portal', name: 'Portal launch' },
  ];

  function soundIds() {
    return SOUND_REGISTRY.filter((item) => item.role !== 'entry').map((item) => item.id);
  }

  function defaultToggles() {
    const toggles = {};
    for (const id of soundIds()) toggles[id] = true;
    return toggles;
  }

  function defaults() {
    return {
      muted: true,
      toggles: defaultToggles(),
      a10: false,
    };
  }

  function a10Enabled(value) {
    if (value === true || value === 'a10' || value === 'warthog') return true;
    if (value && typeof value === 'object') {
      if (typeof value.a10 === 'boolean') return value.a10;
      return a10Enabled(value.entry);
    }
    return false;
  }

  function cloneState(state) {
    return {
      muted: !!state.muted,
      toggles: Object.assign(defaultToggles(), state.toggles || {}),
      a10: a10Enabled(state),
    };
  }

  function readStorage(storage) {
    if (!storage) return null;
    try {
      const raw = storage.getItem(STORAGE_KEY);
      if (raw) return JSON.parse(raw);
    } catch (err) {}
    return null;
  }

  function migrateA10(saved) {
    if (!saved || typeof saved !== 'object') return false;
    if (typeof saved.a10 === 'boolean') return saved.a10;
    return saved.entry === 'a10' || saved.entry === 'warthog';
  }

  function load(storage) {
    const state = defaults();
    const saved = readStorage(storage);
    if (saved && typeof saved === 'object') {
      if (typeof saved.muted === 'boolean') state.muted = saved.muted;
      if (saved.toggles && typeof saved.toggles === 'object') {
        for (const id of soundIds()) {
          if (typeof saved.toggles[id] === 'boolean') state.toggles[id] = saved.toggles[id];
        }
      }
      state.a10 = migrateA10(saved);
      return state;
    }
    try {
      const legacy = storage && storage.getItem(LEGACY_MUTE_KEY);
      if (legacy === 'on') state.muted = false;
      else if (legacy === 'off') state.muted = true;
    } catch (err) {}
    return state;
  }

  function save(storage, state) {
    if (!storage) return;
    const next = cloneState(state);
    try {
      storage.setItem(STORAGE_KEY, JSON.stringify(next));
      storage.setItem(LEGACY_MUTE_KEY, next.muted ? 'off' : 'on');
    } catch (err) {}
  }

  function canPlay(state, soundId) {
    if (!state || state.muted) return false;
    if (!soundId) return false;
    if (state.toggles && state.toggles[soundId] === false) return false;
    return true;
  }

  function entryPlan(stateOrFlag) {
    if (a10Enabled(stateOrFlag)) {
      return {
        a10: true,
        playFire: true,
        playHits: true,
        silentGap: WARTHOG_REVEAL_GAP,
        waitForCenter: true,
        waitForFire: true,
        popStep: WARTHOG_POP_STEP,
      };
    }
    return {
      a10: false,
      playFire: false,
      playHits: false,
      silentGap: DEFAULT_REVEAL_GAP,
      waitForCenter: false,
      waitForFire: false,
      popStep: WARTHOG_POP_STEP,
    };
  }

  function revealGapMs(stateOrFlag) {
    return Math.round(entryPlan(stateOrFlag).silentGap * 1000);
  }

  function renderList(state) {
    const on = a10Enabled(state);
    return SOUND_REGISTRY.filter((item) => !item.parent || on).map((item) => ({
      id: item.id,
      name: item.name,
      role: item.role || 'sound',
      parent: item.parent || null,
    }));
  }

  function defaultPopDelay(appCount) {
    const maxApps = Math.max(1, appCount || 1);
    return Math.max(0.034, Math.min(0.065, 2.15 / maxApps));
  }

  function footerNote(state) {
    const allOn = soundIds().every((id) => state.toggles[id] !== false);
    const muteBit = state.muted ? 'master mute is on' : 'master mute is off';
    if (allOn) return 'Enabled by default · ' + muteBit;
    return 'Some sounds are off · ' + muteBit;
  }

  function statusLine(state) {
    return state.muted ? 'ALL SOUNDS MUTED - TAP SPEAKER TO UNMUTE' : '';
  }

  const api = {
    STORAGE_KEY,
    LEGACY_MUTE_KEY,
    A10_ID,
    WARTHOG_TOOLTIP,
    SOUND_REGISTRY,
    soundIds,
    defaults,
    cloneState,
    load,
    save,
    canPlay,
    entryPlan,
    revealGapMs,
    renderList,
    a10Enabled,
    migrateA10,
    defaultPopDelay,
    footerNote,
    statusLine,
  };

  root.GalaxySound = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
