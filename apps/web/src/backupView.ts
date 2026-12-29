// Pure helpers for the backup UI. They mirror the 4A routes exactly and stay
// dependency-free so the Node test can import this file without a browser.

export const BACKUP_SCHEMA_VERSION = 'workbench-backup-v1';
export const BACKUP_MAX_BYTES = 10 * 1024 * 1024;

export interface ImportSummary {
  schema_version: string;
  imported: number;
  skipped: number;
  details?: Record<string, {imported: number; skipped: number; first_error?: string}>;
}

/** `interview-workbench-backup-YYYYMMDD.json` in local time. */
export function buildBackupFilename(date: Date = new Date()): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `interview-workbench-backup-${year}${month}${day}.json`;
}

/** One honest sentence about what the import did (merge, never overwrite). */
export function formatImportSummary(result: ImportSummary): string {
  const imported = Number.isFinite(result?.imported) ? result.imported : 0;
  const skipped = Number.isFinite(result?.skipped) ? result.skipped : 0;
  const head = `恢复完成：新导入 ${imported} 条`;
  const tail = skipped ? `，已存在自动跳过 ${skipped} 条（不覆盖原数据）` : '，没有需要跳过的记录';
  const failed = Object.entries(result?.details ?? {})
    .filter(([, row]) => row.first_error)
    .map(([name]) => name);
  return `${head}${tail}。${failed.length ? `以下分组有无法写入的记录：${failed.join('、')}。` : ''}`;
}

/** Friendly Chinese text for the stable backup codes (plus a JSON parse error). */
export function backupErrorText(error: unknown): string {
  const code = typeof error === 'object' && error !== null
    ? String((error as { code?: unknown }).code ?? '') : '';
  switch (code) {
    case 'backup_too_large':
      return '备份文件超过 10 MiB 上限，请拆分后再导入。';
    case 'backup_invalid_json':
      return '文件不是有效的 JSON，请确认选择的是导出的备份文件。';
    case 'backup_schema_invalid':
      return '这不是 workbench-backup-v1 备份，或包含未知字段；请使用本应用导出的文件。';
    case 'authentication_required':
    case 'unauthorized':
      return '登录已过期，请重新登录后再试。';
    default:
      break;
  }
  if (error instanceof SyntaxError) return '文件不是有效的 JSON，请确认选择的是导出的备份文件。';
  return '导入失败，请检查文件后重试。';
}
