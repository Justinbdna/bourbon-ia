import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const MAX_FILE_BYTES = 150 * 1024;
const OUTPUT_FILE = 'bourbon-ia-snapshot.txt';

const INCLUDE_ROOTS = [
  'README.md',
  'SECURITY.md',
  'package.json',
  'requirements.txt',
  'vercel.json',
  'vite.config.js',
  '.env.example',
  'api',
  'src',
  'scripts',
  'docs',
  'docker',
  '.github/workflows',
];

const EXCLUDED_DIRS = new Set([
  '.git',
  'node_modules',
  'dist',
  'build',
  '.venv',
  'venv',
  '__pycache__',
  '.pytest_cache',
  'hackathon-an-2026',
  'reports',
  'corpus_an',
]);

const TREE_EXCLUDED_PREFIXES = [
  '.agents',
  '.claude',
  '.vscode',
  '.vercel',
  'data/raw',
  'data/clean',
  'data/confidentiel',
];

const EXCLUDED_EXTENSIONS = new Set([
  '.db',
  '.mp4',
  '.mov',
  '.pdf',
  '.png',
  '.jpg',
  '.jpeg',
  '.webp',
  '.gif',
  '.ico',
  '.zip',
  '.rtf',
  '.docx',
  '.xlsx',
  '.xls',
  '.xml',
  '.pyc',
]);

const EXCLUDED_EXACT_NAMES = new Set([
  'package-lock.json',
  'yarn.lock',
  'pnpm-lock.yaml',
  'bourbon-ia-snapshot.txt',
  '.DS_Store',
]);

function toPosix(p) {
  return p.split(path.sep).join('/');
}

function isExcludedPath(relPosix, isDirectory) {
  const parts = relPosix.split('/').filter(Boolean);
  for (const part of parts) {
    if (EXCLUDED_DIRS.has(part)) return true;
  }
  if (isDirectory) return false;

  const base = path.posix.basename(relPosix);
  const lowerBase = base.toLowerCase();

  if (EXCLUDED_EXACT_NAMES.has(base)) return true;
  if (relPosix.startsWith('src/data/sampleAmendments')) return true;
  if (base.startsWith('.env') && base !== '.env.example') return true;
  if (
    lowerBase.endsWith('.json') &&
    (lowerBase.includes('service-account') ||
      lowerBase.includes('credentials') ||
      lowerBase.startsWith('gdrive'))
  ) {
    return true;
  }

  if (lowerBase.includes('.sqlite')) return true;
  const ext = path.posix.extname(lowerBase);
  if (EXCLUDED_EXTENSIONS.has(ext)) return true;

  return false;
}

function runGit(args) {
  try {
    return execFileSync('git', args, {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: 5000,
    }).trim();
  } catch {
    return '';
  }
}

function getBranch() {
  return process.env.GITHUB_REF_NAME || runGit(['rev-parse', '--abbrev-ref', 'HEAD']) || 'unknown';
}

function getCommitShort() {
  const envSha = (process.env.GITHUB_SHA || '').trim();
  if (envSha) return envSha.slice(0, 7);
  return runGit(['rev-parse', '--short', 'HEAD']) || 'unknown';
}

function getRecentCommits() {
  const out = runGit(['log', '-n', '15', '--oneline']);
  return out || 'indisponible';
}

function inferRepository() {
  if (process.env.GITHUB_REPOSITORY) return process.env.GITHUB_REPOSITORY;
  const remote = runGit(['config', '--get', 'remote.origin.url']);
  const match = remote.match(/github\.com[:/]([^/]+\/[^/.]+)(?:\.git)?$/);
  return match ? match[1] : 'Justinbdna/bourbon-ia';
}

async function fetchGitHubSummary() {
  const token = process.env.GITHUB_TOKEN;
  const repo = inferRepository();

  if (token) {
    try {
      const headers = {
        Accept: 'application/vnd.github+json',
        Authorization: `Bearer ${token}`,
        'User-Agent': 'bourbon-ia-snapshot-generator',
      };
      const [issuesRes, prsRes] = await Promise.all([
        fetch(`https://api.github.com/repos/${repo}/issues?state=open&per_page=15`, { headers }),
        fetch(
          `https://api.github.com/repos/${repo}/pulls?state=all&sort=updated&direction=desc&per_page=10`,
          { headers },
        ),
      ]);

      if (!issuesRes.ok || !prsRes.ok) {
        return {
          issuesText: `indisponible (API HTTP ${issuesRes.status}/${prsRes.status})`,
          prsText: `indisponible (API HTTP ${issuesRes.status}/${prsRes.status})`,
        };
      }

      const rawIssues = await issuesRes.json();
      const openIssues = rawIssues.filter((item) => !item.pull_request);
      const prs = await prsRes.json();

      const issuesText =
        openIssues.length > 0
          ? openIssues.map((i) => `- #${i.number} ${i.title}`).join('\n')
          : '- Aucune issue ouverte';
      const prsText =
        prs.length > 0
          ? prs.map((p) => `- #${p.number} [${p.state}] ${p.title}`).join('\n')
          : '- Aucune PR récente';

      return { issuesText, prsText };
    } catch {
      // Fallback below
    }
  }

  try {
    const issuesOut = execFileSync(
      'gh',
      ['issue', 'list', '-R', repo, '--state', 'open', '--limit', '15'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 4000 },
    ).trim();
    const prsOut = execFileSync(
      'gh',
      ['pr', 'list', '-R', repo, '--state', 'all', '--limit', '10'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 4000 },
    ).trim();
    return {
      issuesText: issuesOut || '- Aucune issue ouverte',
      prsText: prsOut || '- Aucune PR récente',
    };
  } catch {
    return {
      issuesText: 'indisponible en local',
      prsText: 'indisponible en local',
    };
  }
}

function buildCompactTree(dirPath = '.', prefix = '') {
  const lines = [];
  let entries;
  try {
    entries = fs.readdirSync(dirPath, { withFileTypes: true });
  } catch {
    return lines;
  }

  const visible = entries
    .filter((entry) => {
      const rel = toPosix(path.join(dirPath === '.' ? '' : dirPath, entry.name));
      if (TREE_EXCLUDED_PREFIXES.some((prefix) => rel === prefix || rel.startsWith(`${prefix}/`))) {
        return false;
      }
      return !isExcludedPath(rel, entry.isDirectory());
    })
    .sort((a, b) => {
      if (a.isDirectory() !== b.isDirectory()) return a.isDirectory() ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

  visible.forEach((entry, index) => {
    const isLast = index === visible.length - 1;
    const connector = isLast ? '└── ' : '├── ';
    const childPrefix = prefix + (isLast ? '    ' : '│   ');
    const rel = toPosix(path.join(dirPath === '.' ? '' : dirPath, entry.name));

    if (entry.isDirectory()) {
      lines.push(`${prefix}${connector}${entry.name}/`);
      lines.push(...buildCompactTree(rel, childPrefix));
    } else {
      lines.push(`${prefix}${connector}${entry.name}`);
    }
  });

  return lines;
}

function collectFiles() {
  const included = [];
  const omitted = [];
  const seen = new Set();

  function walk(target) {
    if (!fs.existsSync(target)) return;
    const stat = fs.statSync(target);
    const rel = toPosix(target);

    if (stat.isDirectory()) {
      if (isExcludedPath(rel, true)) return;
      for (const entry of fs.readdirSync(target).sort()) {
        walk(path.join(target, entry));
      }
      return;
    }

    if (!stat.isFile() || seen.has(rel) || isExcludedPath(rel, false)) return;
    seen.add(rel);

    if (stat.size > MAX_FILE_BYTES) {
      omitted.push({ path: rel, size: stat.size });
      return;
    }

    included.push({ path: rel, size: stat.size });
  }

  INCLUDE_ROOTS.forEach(walk);
  return { included, omitted };
}

function formatFileSection(filePath) {
  const raw = fs.readFileSync(filePath, 'utf8');
  const lines = raw.split(/\r?\n/);
  const numbered = lines
    .map((line, idx) => `${String(idx + 1).padStart(4, ' ')} | ${line}`)
    .join('\n');
  return `===== FILE: ${filePath} (${lines.length} lines) =====\n${numbered}\n`;
}

async function main() {
  const { included, omitted } = collectFiles();
  const { issuesText, prsText } = await fetchGitHubSummary();
  const treeLines = buildCompactTree('.');

  const body = included.map((f) => formatFileSection(f.path)).join('\n');

  const indexLines = [
    ...included.map((f) => `- ${f.path} (${(f.size / 1024).toFixed(1)} KB)`),
    ...omitted.map((f) => `- ${f.path} [OMITTED: > 150 KB] (${(f.size / 1024).toFixed(1)} KB)`),
  ];

  const buildContent = (totalBytesFormatted) =>
    [
      '# Bourbon.ia Snapshot',
      'Project: Bourbon.ia',
      `Branch: ${getBranch()}`,
      `Commit: ${getCommitShort()}`,
      `Updated: ${new Date().toISOString()}`,
      `Files Included: ${included.length}`,
      `Files Omitted (> 150 KB): ${omitted.length}`,
      `Total Size: ${totalBytesFormatted}`,
      '',
      '## 15 derniers commits',
      getRecentCommits(),
      '',
      '## Issues ouvertes',
      issuesText,
      '',
      '## PRs récentes',
      prsText,
      '',
      '## Arborescence compacte du dépôt',
      '.',
      ...treeLines,
      '',
      '## Index des fichiers',
      ...indexLines,
      '',
      body,
    ].join('\n');

  // Compute exact final byte size by iterating once with the formatted size string
  const draft = buildContent('0.0 KB (0 bytes)');
  const approxBytes = Buffer.byteLength(draft, 'utf8');
  const sizeLabel = `${(approxBytes / 1024).toFixed(1)} KB (${approxBytes} bytes)`;
  const finalContent = buildContent(sizeLabel);
  const finalBytes = Buffer.byteLength(finalContent, 'utf8');
  const exactSizeLabel = `${(finalBytes / 1024).toFixed(1)} KB (${finalBytes} bytes)`;
  const output = finalContent.replace(sizeLabel, exactSizeLabel);

  fs.writeFileSync(OUTPUT_FILE, output, 'utf8');
  console.log(
    `Generated ${OUTPUT_FILE}: ${included.length} files included, ${omitted.length} omitted (> 150 KB), ${(Buffer.byteLength(output, 'utf8') / 1024).toFixed(1)} KB total.`,
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
