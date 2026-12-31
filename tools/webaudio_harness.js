(async () => {
  const root =
    window.tier1Sfx ||
    (window.__g && window.__g.tier1Sfx) ||
    window.tier1_sfx ||
    window.Tier1Sfx ||
    window.tier1SFX ||
    null;
  if (!root) {
    return { status: "missing", cues: [] };
  }

  const results = [];

  const scoreBuffer = (rendered, name) => {
    let peak = 0;
    let sumSq = 0;
    let clipped = 0;
    let samples = 0;
    for (let c = 0; c < rendered.numberOfChannels; c++) {
      const data = rendered.getChannelData(c);
      for (let i = 0; i < data.length; i++) {
        const sample = data[i];
        const mag = Math.abs(sample);
        if (mag > peak) peak = mag;
        sumSq += sample * sample;
        if (mag >= 0.999) clipped += 1;
        samples += 1;
      }
    }
    const rms = samples ? Math.sqrt(sumSq / samples) : 0;
    const silent = peak < 1e-4 && rms < 1e-5;
    const isClipped = peak > 1.0 || (samples > 0 && clipped / samples > 0.001);
    return {
      name,
      ok: !silent && !isClipped,
      peak,
      rms,
      silent,
      clipped: isClipped,
    };
  };

  // claire/tier1 exposes an OfflineAudioContext renderer on the cue object.
  if (typeof root.render === "function") {
    const kinds = [
      "wake",
      "collapse",
      "outage",
      "outageHit",
      "recover",
      "select",
      "edge",
      "edgeUse",
      "edgeDown",
      "launch",
      "hover",
    ];
    for (const kind of kinds) {
      try {
        const out = await root.render(kind);
        const peak = out && typeof out.peak === "number" ? out.peak : 0;
        const silent = !out || out.ok === false || peak < 1e-4;
        const clipped = peak > 1.0;
        results.push({
          name: "tier1Sfx.render." + kind,
          ok: Boolean(out && out.ok) && !silent && !clipped && !out.error,
          peak,
          silent,
          clipped,
          error: out && out.error ? String(out.error) : undefined,
        });
      } catch (err) {
        results.push({
          name: "tier1Sfx.render." + kind,
          ok: false,
          error: String(err && err.message ? err.message : err),
        });
      }
    }
  } else {
    const cues = [];
    const visit = (value, prefix) => {
      if (!value) return;
      if (typeof value === "function") {
        cues.push({ name: prefix, fn: value });
        return;
      }
      if (typeof value === "object") {
        for (const key of Object.keys(value)) {
          if (key.startsWith("_")) continue;
          visit(value[key], prefix ? prefix + "." + key : key);
        }
      }
    };
    visit(root, "tier1Sfx");
    if (!cues.length) {
      return { status: "empty", cues: [] };
    }
    for (const cue of cues) {
      const sampleRate = 48000;
      const duration = 1.25;
      const ctx = new OfflineAudioContext(1, Math.ceil(sampleRate * duration), sampleRate);
      let callError = null;
      try {
        const maybe = cue.fn.length >= 1 ? cue.fn(ctx) : cue.fn();
        if (maybe && typeof maybe.then === "function") {
          await maybe;
        }
      } catch (err) {
        try {
          const maybe = cue.fn(ctx, ctx.destination);
          if (maybe && typeof maybe.then === "function") {
            await maybe;
          }
          callError = null;
        } catch (err2) {
          callError = String(err2 && err2.message ? err2.message : err2);
        }
      }
      if (callError) {
        results.push({ name: cue.name, ok: false, error: callError });
        continue;
      }
      try {
        const rendered = await ctx.startRendering();
        results.push(scoreBuffer(rendered, cue.name));
      } catch (err) {
        results.push({
          name: cue.name,
          ok: false,
          error: "startRendering failed: " + String(err && err.message ? err.message : err),
        });
      }
    }
  }

  if (!results.length) {
    return { status: "empty", cues: [] };
  }
  const failed = results.filter((item) => !item.ok);
  return {
    status: failed.length ? "fail" : "ok",
    cues: results,
  };
})()
