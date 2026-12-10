'use strict';

// Shared frontend configuration. Load after rules.js and before app.js.
const SITES = ['VNDL', 'VNDB'];
const WMS_ZONE_OPTIONS = [
  'NRP',
  'A1',
  'AT',
  'AT1',
  'AV',
  'B',
  'BT',
  'C',
  'CMBC',
  'CMBO',
  'CMMT',
  'DBC',
  'DBP',
  'DMT',
  'DRT',
  'DWH',
  'EBD',
  'IMBC',
  'IMIB',
  'IMIV',
  'IMOB',
  'IMRT',
  'MAOA',
  'MI',
  'MO',
  'NSEL',
  'OS',
  'RS',
  'TS',
  'XS',
];
const LABELS = { VNDL: 'Kho VNDL', VNDB: 'Kho VNDB' };
const SCAN_ORDER = [
  { col: 23, label: 'X' },
  { col: 7, label: 'H' },
  { col: 24, label: 'Y' },
];
