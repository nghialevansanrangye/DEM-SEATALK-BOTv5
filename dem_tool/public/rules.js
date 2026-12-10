/* DEM location rules transcribed from Autofil BF!Y2 for VNDL/VNDB.
 * Both workbooks were inspected in Excel OOXML; their Google Sheets-only
 * IFS(REGEXMATCH(...)) expressions export as __xludf.DUMMYFUNCTION.
 * No guessed warehouse/location IDs: all DWH/DMT results come from the active
 * Cell list.26 sheet's P27:P36 (not a hard-coded month).
 */
(function (root) {
  'use strict';
  const RANK_RATIO = Object.freeze({
    'Minor（1%-10%）': '10%',
    'Moderate（21%-30%）': '30%',
    'Major（41%-50%)': '50%',
    'Severe（61%-70%）': '70%',
    'Severe（71%-80%）': '80%',
    'Critical（91%-100%）': '100%',
  });
  function percentFraction(raw) {
    const text = String(raw ?? '')
      .replace(',', '.')
      .trim();
    if (!text) return null;
    const value = Number(text.replace(/%$/, ''));
    if (!Number.isFinite(value)) return null;
    return text.endsWith('%') || Math.abs(value) > 1 ? value / 100 : value;
  }
  function readCell(rows, a1) {
    const match = /^([A-Z]+)([1-9]\d*)$/.exec(a1);
    if (!match || !Array.isArray(rows)) return '';
    let col = 0;
    for (const letter of match[1]) col = col * 26 + letter.charCodeAt(0) - 64;
    return String(rows[Number(match[2]) - 1]?.[col - 1] ?? '').trim();
  }
  function vndbIbLocation(values, rows, left) {
    const group = String(values[33] || '')
      .trim()
      .toUpperCase();
    if (!['VNA', 'VNN', 'VNVL', 'VNS'].includes(group)) return '';
    const month = /(?:T|Tháng\s*)?(\d{1,2})(?:[./]|$)/i.exec(String(values[3] || '').trim());
    if (!month || Number(month[1]) < 1 || Number(month[1]) > 12) return '';
    const damage = Math.round((1 - left) * 1000000) / 10000;
    const matches = new Set();
    for (const row of rows || []) {
      const loc = String(row[15] || '').trim();
      if (!loc.startsWith('VNDB-')) continue;
      if (
        String(row[19] || '')
          .trim()
          .toUpperCase() !==
        'DAMAGE BY ' + group
      )
        continue;
      const locMonth = loc.split('-').at(-2);
      if (Number(locMonth) !== Number(month[1])) continue;
      const band = /^\s*(>=|<|≥)\s*(\d+(?:[.,]\d+)?)\s*%\s*damage\s*$/i.exec(String(row[16] || ''));
      if (!band) continue;
      const threshold = Number(band[2].replace(',', '.'));
      if (band[1] === '<' ? damage < threshold : damage >= threshold) matches.add(loc);
    }
    return matches.size === 1 ? [...matches][0] : '';
  }
  function locationId(site, values, rows) {
    if (!['VNDL', 'VNDB'].includes(site) || !Array.isArray(values)) return '';
    const type = String(values[4] ?? '').trim(); // E: Type
    const reason = String(values[21] ?? '').trim(); // V: Detail reasons
    if (/missing/i.test(type) || /missing/i.test(reason)) return '';
    const mapLocation = String(values[23] ?? '').trim(); // X: MAP LOCATION
    const left = percentFraction(values[14]); // O: Value left (%)
    if (site === 'VNDL' && type === 'Expired') return 'VNDL-EBD-01-01-10-01';
    if (left === null || left < 0 || left > 1 || !rows) return '';
    if (site === 'VNDB' && reason === 'Damage in IB process')
      return vndbIbLocation(values, rows, left);
    const local = mapLocation.toUpperCase();
    let target = null;
    if (reason === 'Damage in TBS IV Process') {
      // VNDL checks O>0; VNDB uses an O>30% split.
      target = site === 'VNDL' ? (left > 0 ? 29 : 27) : left > 0.3 ? 29 : 27;
    } else if (reason === 'Damage in OB process') {
      target = site === 'VNDL' ? (left > 0 ? 30 : 28) : left > 0.3 ? 30 : 28;
    } else if (reason === 'Damage in MTI process') {
      const match = new RegExp('^' + site + '-NRP-01-01-([123])-0[1-4]$').exec(local);
      if (match) {
        const group = Number(match[1]);
        if (site === 'VNDL') target = (left > 0 ? 33 : 30) + group;
        else if (left === 0) target = 30 + group;
        else if (left > 0) target = 33 + group;
      }
    }
    if (!target) return '';
    // A Cell List with explicit damage bands owns the threshold, not a legacy formula.
    const pairs = [
      [27, 29],
      [28, 30],
      [31, 34],
      [32, 35],
      [33, 36],
    ];
    const pair = pairs.find((candidates) => candidates.includes(target));
    const bands = pair.map((row) => ({
      row,
      band: /^\s*(>=|<=|>|<|=|≥|≤)\s*(\d+(?:[.,]\d+)?)\s*%\s*damage\s*$/i.exec(
        readCell(rows, 'Q' + row),
      ),
    }));
    if (bands.some((item) => item.band)) {
      if (left < 0 || left > 1 || bands.some((item) => !item.band)) return '';
      const damage = Math.round((1 - left) * 1000000) / 10000;
      const matches = bands.filter(({ band }) => {
        const threshold = Number(band[2].replace(',', '.'));
        switch (band[1]) {
          case '>=':
          case '≥':
            return damage >= threshold;
          case '<=':
          case '≤':
            return damage <= threshold;
          case '>':
            return damage > threshold;
          case '<':
            return damage < threshold;
          default:
            return damage === threshold;
        }
      });
      if (matches.length !== 1) return '';
      target = matches[0].row;
    }
    const location = readCell(rows, 'P' + target);
    return location;
  }
  function deriveRank(values, source) {
    if (source === 15) values[16] = RANK_RATIO[String(values[15] ?? '')] || '';
    if (source === 15 || source === 16) {
      const ratio = percentFraction(values[16]);
      values[14] = ratio === null ? '' : String(Math.round((1 - ratio) * 10000) / 100) + '%';
    }
    return values;
  }
  const hiddenInventoryColumns = new Set([11, 12, 13, 18, 19, 20, 25, 26]);
  const commonInventoryColumns = Object.freeze(
    Array.from({ length: 31 }, (_, i) => i).filter((i) => !hiddenInventoryColumns.has(i)),
  );
  const api = Object.freeze({
    commonInventoryColumns,
    RANK_RATIO,
    percentFraction,
    readCell,
    locationId,
    deriveRank,
  });
  root.DEM_RULES = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
