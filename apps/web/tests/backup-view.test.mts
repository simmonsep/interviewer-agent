// Offline contract test of the backup helpers (no browser, no model).
//   node apps/web/tests/backup-view.test.mts
import assert from 'node:assert/strict';
import {buildBackupFilename, backupErrorText, formatImportSummary} from '../src/backupView.ts';

assert.equal(buildBackupFilename(new Date(2026, 11, 22)), 'interview-workbench-backup-20261222.json');
assert.equal(buildBackupFilename(new Date(2026, 0, 5)), 'interview-workbench-backup-20260105.json');
assert.match(buildBackupFilename(), /^interview-workbench-backup-\d{8}\.json$/);

const merged = formatImportSummary({schema_version: 'workbench-backup-v1', imported: 3, skipped: 2});
assert.match(merged, /新导入 3 条/);
assert.match(merged, /跳过 2 条/);
assert.match(merged, /不覆盖/);
const clean = formatImportSummary({schema_version: 'workbench-backup-v1', imported: 2, skipped: 0});
assert.match(clean, /没有需要跳过/);
const partial = formatImportSummary({schema_version: 'workbench-backup-v1', imported: 0, skipped: 1,
  details: {'goals.goals': {imported: 0, skipped: 1, first_error: '23503'}}});
assert.match(partial, /goals\.goals/);
assert.doesNotMatch(clean, /无法写入/);

assert.match(backupErrorText({code: 'backup_too_large'}), /10 MiB/);
assert.match(backupErrorText({code: 'backup_invalid_json'}), /JSON/);
assert.match(backupErrorText({code: 'backup_schema_invalid'}), /workbench-backup-v1/);
assert.match(backupErrorText({code: 'authentication_required'}), /登录/);
assert.match(backupErrorText(new SyntaxError('bad')), /JSON/);
assert.equal(backupErrorText({code: 'something_else'}), '导入失败，请检查文件后重试。');

console.log('PASS backup view: filename, summary, errors');
