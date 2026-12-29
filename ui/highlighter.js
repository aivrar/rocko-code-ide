/**
 * Pure ES module VS Code Dark+ syntax highlighter and diff utilities for Rocko Code IDE.
 * Zero dependencies, zero DOM HTML injection — builds DOM nodes strictly via createElement/textContent.
 */

const MAX_HIGHLIGHT_CHARS = 240000;
const MAX_HIGHLIGHT_LINES = 4000;

const EXT_TO_LANG = Object.freeze({
  py: 'python',
  pyi: 'python',
  pyw: 'python',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  jsx: 'javascript',
  ts: 'typescript',
  mts: 'typescript',
  cts: 'typescript',
  tsx: 'typescript',
  rs: 'rust',
  json: 'json',
  jsonc: 'json',
  html: 'html',
  htm: 'html',
  xml: 'html',
  svg: 'html',
  css: 'css',
  scss: 'css',
  less: 'css',
  md: 'markdown',
  markdown: 'markdown',
  sh: 'bash',
  bash: 'bash',
  zsh: 'bash',
  env: 'bash',
  yml: 'yaml',
  yaml: 'yaml',
  toml: 'yaml',
  ini: 'yaml',
  cfg: 'yaml',
  sql: 'sql',
  go: 'go',
});

const LANG_LABELS = Object.freeze({
  python: 'Python',
  javascript: 'JavaScript',
  typescript: 'TypeScript',
  rust: 'Rust',
  json: 'JSON',
  html: 'HTML',
  css: 'CSS',
  markdown: 'Markdown',
  bash: 'Shell Script',
  yaml: 'YAML',
  sql: 'SQL',
  go: 'Go',
  plaintext: 'Plain Text',
});

const LANGUAGE_SPECS = Object.freeze({
  python: {
    lineComment: '#',
    tripleQuotes: true,
    decorators: true,
    control: new Set([
      'if', 'elif', 'else', 'for', 'while', 'break', 'continue', 'return',
      'yield', 'try', 'except', 'finally', 'raise', 'with', 'as', 'pass',
      'import', 'from', 'assert', 'match', 'case', 'await',
    ]),
    keywords: new Set([
      'def', 'class', 'lambda', 'async', 'global', 'nonlocal', 'del',
      'in', 'is', 'not', 'and', 'or',
    ]),
    constants: new Set(['True', 'False', 'None', 'self', 'cls']),
    builtins: new Set([
      'print', 'len', 'range', 'dict', 'list', 'set', 'tuple', 'str', 'int',
      'float', 'bool', 'bytes', 'object', 'type', 'isinstance', 'issubclass',
      'enumerate', 'zip', 'map', 'filter', 'sorted', 'reversed', 'sum', 'min',
      'max', 'any', 'all', 'open', 'super', 'property', 'staticmethod',
      'classmethod', 'Exception', 'ValueError', 'TypeError', 'KeyError',
      'RuntimeError', 'OSError', 'Path',
    ]),
  },
  javascript: {
    lineComment: '//',
    blockComment: true,
    templateStrings: true,
    control: new Set([
      'if', 'else', 'for', 'while', 'do', 'switch', 'case', 'default',
      'break', 'continue', 'return', 'try', 'catch', 'finally', 'throw',
      'import', 'export', 'from', 'as', 'await', 'yield',
    ]),
    keywords: new Set([
      'const', 'let', 'var', 'function', 'class', 'extends', 'new', 'typeof',
      'instanceof', 'in', 'of', 'delete', 'void', 'async', 'static', 'get', 'set',
    ]),
    constants: new Set(['true', 'false', 'null', 'undefined', 'NaN', 'Infinity', 'this', 'super']),
    builtins: new Set([
      'Array', 'Object', 'String', 'Number', 'Boolean', 'Map', 'Set', 'WeakMap',
      'Promise', 'Error', 'RegExp', 'Date', 'JSON', 'Math', 'Console', 'console',
      'window', 'document', 'Intl', 'TextEncoder', 'TextDecoder', 'URL',
    ]),
  },
  typescript: {
    lineComment: '//',
    blockComment: true,
    templateStrings: true,
    control: new Set([
      'if', 'else', 'for', 'while', 'do', 'switch', 'case', 'default',
      'break', 'continue', 'return', 'try', 'catch', 'finally', 'throw',
      'import', 'export', 'from', 'as', 'await', 'yield',
    ]),
    keywords: new Set([
      'const', 'let', 'var', 'function', 'class', 'extends', 'implements',
      'interface', 'type', 'enum', 'namespace', 'declare', 'readonly', 'abstract',
      'public', 'private', 'protected', 'new', 'typeof', 'keyof', 'infer',
      'instanceof', 'in', 'of', 'delete', 'void', 'async', 'static', 'get', 'set',
    ]),
    constants: new Set(['true', 'false', 'null', 'undefined', 'NaN', 'Infinity', 'this', 'super']),
    builtins: new Set([
      'string', 'number', 'boolean', 'unknown', 'any', 'never', 'void', 'object',
      'Record', 'Partial', 'Required', 'Readonly', 'Pick', 'Omit', 'Promise',
      'Array', 'Map', 'Set', 'Error', 'JSON', 'Math',
    ]),
  },
  rust: {
    lineComment: '//',
    blockComment: true,
    control: new Set([
      'if', 'else', 'match', 'for', 'while', 'loop', 'break', 'continue',
      'return', 'use', 'mod', 'as', 'where', 'in', 'await',
    ]),
    keywords: new Set([
      'fn', 'let', 'mut', 'const', 'static', 'struct', 'enum', 'trait', 'impl',
      'type', 'pub', 'crate', 'super', 'self', 'Self', 'async', 'move', 'ref',
      'unsafe', 'extern', 'dyn',
    ]),
    constants: new Set(['true', 'false', 'Some', 'None', 'Ok', 'Err']),
    builtins: new Set([
      'u8', 'u16', 'u32', 'u64', 'u128', 'usize', 'i8', 'i16', 'i32', 'i64',
      'i128', 'isize', 'f32', 'f64', 'bool', 'char', 'str', 'String', 'Vec',
      'Option', 'Result', 'Box', 'Rc', 'Arc', 'HashMap', 'HashSet',
    ]),
  },
  go: {
    lineComment: '//',
    blockComment: true,
    backtickRaw: true,
    control: new Set([
      'if', 'else', 'switch', 'case', 'default', 'for', 'range', 'break',
      'continue', 'return', 'goto', 'fallthrough', 'defer', 'go', 'select',
      'import', 'package',
    ]),
    keywords: new Set([
      'func', 'var', 'const', 'type', 'struct', 'interface', 'map', 'chan',
    ]),
    constants: new Set(['true', 'false', 'nil', 'iota']),
    builtins: new Set([
      'string', 'bool', 'byte', 'rune', 'error', 'any', 'int', 'int8', 'int16',
      'int32', 'int64', 'uint', 'uint8', 'uint16', 'uint32', 'uint64', 'uintptr',
      'float32', 'float64', 'make', 'len', 'cap', 'append', 'copy', 'delete',
      'new', 'panic', 'recover', 'close', 'fmt',
    ]),
  },
  bash: {
    lineComment: '#',
    control: new Set([
      'if', 'then', 'else', 'elif', 'fi', 'for', 'in', 'do', 'done', 'while',
      'until', 'case', 'esac', 'return', 'exit', 'break', 'continue', 'source',
    ]),
    keywords: new Set(['function', 'local', 'export', 'readonly', 'declare', 'unset', 'set', 'shift']),
    constants: new Set(['true', 'false']),
    builtins: new Set([
      'echo', 'printf', 'cd', 'pwd', 'ls', 'cat', 'grep', 'rg', 'sed', 'awk',
      'find', 'git', 'python', 'python3', 'pytest', 'ruff', 'node', 'npm', 'test',
    ]),
  },
  sql: {
    lineComment: '--',
    blockComment: true,
    caseInsensitive: true,
    control: new Set([
      'SELECT', 'FROM', 'WHERE', 'JOIN', 'LEFT', 'RIGHT', 'INNER', 'OUTER',
      'ON', 'GROUP', 'BY', 'ORDER', 'HAVING', 'LIMIT', 'OFFSET', 'UNION',
      'INSERT', 'INTO', 'VALUES', 'UPDATE', 'SET', 'DELETE', 'RETURNING',
      'CASE', 'WHEN', 'THEN', 'ELSE', 'END', 'BEGIN', 'COMMIT', 'ROLLBACK',
    ]),
    keywords: new Set([
      'CREATE', 'ALTER', 'DROP', 'TABLE', 'INDEX', 'VIEW', 'TRIGGER', 'IF',
      'NOT', 'EXISTS', 'PRIMARY', 'KEY', 'FOREIGN', 'REFERENCES', 'UNIQUE',
      'CHECK', 'DEFAULT', 'CONSTRAINT', 'AND', 'OR', 'IN', 'IS', 'AS', 'DISTINCT',
      'ASC', 'DESC', 'PRAGMA', 'AUTOINCREMENT', 'CASCADE',
    ]),
    constants: new Set(['NULL', 'TRUE', 'FALSE', 'CURRENT_TIMESTAMP']),
    builtins: new Set([
      'INTEGER', 'TEXT', 'REAL', 'BLOB', 'NUMERIC', 'VARCHAR', 'BOOLEAN',
      'COUNT', 'SUM', 'AVG', 'MIN', 'MAX', 'COALESCE', 'LOWER', 'UPPER',
    ]),
  },
});

export function detectLanguage(relPath = '', hint = '') {
  const normalizedHint = String(hint || '').trim().toLowerCase();
  if (normalizedHint && LANG_LABELS[normalizedHint]) {
    return normalizedHint;
  }
  if (normalizedHint === 'sh' || normalizedHint === 'shell') return 'bash';
  if (normalizedHint === 'js') return 'javascript';
  if (normalizedHint === 'ts') return 'typescript';
  if (normalizedHint === 'py') return 'python';
  if (normalizedHint === 'md') return 'markdown';
  if (normalizedHint === 'yml') return 'yaml';

  const clean = String(relPath || '').trim().toLowerCase();
  const base = clean.split('/').pop() || '';
  if (base === 'makefile' || base === 'dockerfile') return 'bash';
  const dotIdx = base.lastIndexOf('.');
  if (dotIdx !== -1 && dotIdx < base.length - 1) {
    const ext = base.slice(dotIdx + 1);
    if (EXT_TO_LANG[ext]) return EXT_TO_LANG[ext];
  }
  return 'plaintext';
}

export function languageDisplayName(lang) {
  return LANG_LABELS[lang] || LANG_LABELS.plaintext;
}

export function indentUnitForLanguage(lang) {
  if (lang === 'python' || lang === 'rust' || lang === 'go' || lang === 'sql') {
    return '    ';
  }
  return '  ';
}

function pushToken(tokens, type, text) {
  if (!text) return;
  const last = tokens.length > 0 ? tokens[tokens.length - 1] : null;
  if (last && last.type === type) {
    last.text += text;
  } else {
    tokens.push({ type, text });
  }
}

function tokenizeJsonLine(line) {
  const tokens = [];
  let i = 0;
  const n = line.length;
  while (i < n) {
    const ch = line[i];
    if (ch === ' ' || ch === '\t') {
      let j = i + 1;
      while (j < n && (line[j] === ' ' || line[j] === '\t')) j += 1;
      pushToken(tokens, 'plain', line.slice(i, j));
      i = j;
      continue;
    }
    if (ch === '/' && line[i + 1] === '/') {
      pushToken(tokens, 'comment', line.slice(i));
      break;
    }
    if (ch === '"') {
      let j = i + 1;
      while (j < n) {
        if (line[j] === '\\') {
          j += 2;
          continue;
        }
        if (line[j] === '"') {
          j += 1;
          break;
        }
        j += 1;
      }
      let k = j;
      while (k < n && (line[k] === ' ' || line[k] === '\t')) k += 1;
      const tokenType = line[k] === ':' ? 'property' : 'string';
      pushToken(tokens, tokenType, line.slice(i, j));
      i = j;
      continue;
    }
    if ((ch >= '0' && ch <= '9') || (ch === '-' && line[i + 1] >= '0' && line[i + 1] <= '9')) {
      const m = line.slice(i).match(/^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/);
      if (m) {
        pushToken(tokens, 'number', m[0]);
        i += m[0].length;
        continue;
      }
    }
    const kwMatch = line.slice(i).match(/^(?:true|false|null)\b/);
    if (kwMatch) {
      pushToken(tokens, 'constant', kwMatch[0]);
      i += kwMatch[0].length;
      continue;
    }
    pushToken(tokens, 'operator', ch);
    i += 1;
  }
  return tokens;
}

function tokenizeHtmlLine(line, state) {
  const tokens = [];
  let i = 0;
  const n = line.length;
  while (i < n) {
    if (state.inComment) {
      const end = line.indexOf('-->', i);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 3));
      state.inComment = false;
      i = end + 3;
      continue;
    }
    if (line.startsWith('<!--', i)) {
      state.inComment = true;
      const end = line.indexOf('-->', i + 4);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 3));
      state.inComment = false;
      i = end + 3;
      continue;
    }
    if (line[i] === '<') {
      const tagMatch = line.slice(i).match(/^<\/?[A-Za-z!][A-Za-z0-9:_-]*/);
      if (tagMatch) {
        pushToken(tokens, 'tag', tagMatch[0]);
        i += tagMatch[0].length;
        while (i < n && line[i] !== '>') {
          const ch = line[i];
          if (ch === ' ' || ch === '\t') {
            pushToken(tokens, 'plain', ch);
            i += 1;
          } else if (ch === '"' || ch === "'") {
            let j = i + 1;
            while (j < n && line[j] !== ch) j += 1;
            if (j < n) j += 1;
            pushToken(tokens, 'string', line.slice(i, j));
            i = j;
          } else if (ch === '=' || ch === '/') {
            pushToken(tokens, 'operator', ch);
            i += 1;
          } else {
            const attrMatch = line.slice(i).match(/^[A-Za-z_:][A-Za-z0-9_.:-]*/);
            if (attrMatch) {
              pushToken(tokens, 'attr', attrMatch[0]);
              i += attrMatch[0].length;
            } else {
              pushToken(tokens, 'plain', ch);
              i += 1;
            }
          }
        }
        if (i < n && line[i] === '>') {
          pushToken(tokens, 'tag', '>');
          i += 1;
        }
        continue;
      }
    }
    const nextLt = line.indexOf('<', i + 1);
    if (nextLt === -1) {
      pushToken(tokens, 'plain', line.slice(i));
      break;
    }
    pushToken(tokens, 'plain', line.slice(i, nextLt));
    i = nextLt;
  }
  return tokens;
}

function tokenizeCssLine(line, state) {
  const tokens = [];
  let i = 0;
  const n = line.length;
  while (i < n) {
    if (state.inBlockComment) {
      const end = line.indexOf('*/', i);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 2));
      state.inBlockComment = false;
      i = end + 2;
      continue;
    }
    if (line.startsWith('/*', i)) {
      const end = line.indexOf('*/', i + 2);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        state.inBlockComment = true;
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 2));
      i = end + 2;
      continue;
    }
    const ch = line[i];
    if (ch === '"' || ch === "'") {
      let j = i + 1;
      while (j < n && line[j] !== ch) {
        if (line[j] === '\\') j += 2;
        else j += 1;
      }
      if (j < n) j += 1;
      pushToken(tokens, 'string', line.slice(i, j));
      i = j;
      continue;
    }
    if (ch === '@') {
      const m = line.slice(i).match(/^@[A-Za-z-]+/);
      if (m) {
        pushToken(tokens, 'control', m[0]);
        i += m[0].length;
        continue;
      }
    }
    if (ch === '#') {
      const hex = line.slice(i).match(/^#[0-9a-fA-F]{3,8}\b/);
      if (hex) {
        pushToken(tokens, 'number', hex[0]);
        i += hex[0].length;
        continue;
      }
    }
    const num = line.slice(i).match(/^-?\d+(?:\.\d+)?(?:px|rem|em|vh|vw|%|ms|s|deg|fr)?\b/);
    if (num && (i === 0 || !/[A-Za-z0-9_-]/.test(line[i - 1]))) {
      pushToken(tokens, 'number', num[0]);
      i += num[0].length;
      continue;
    }
    const prop = line.slice(i).match(/^--?[A-Za-z][A-Za-z0-9-]*(?=\s*:)|^[A-Za-z][A-Za-z0-9-]*(?=\s*:)/);
    if (prop) {
      pushToken(tokens, 'property', prop[0]);
      i += prop[0].length;
      continue;
    }
    const varCall = line.slice(i).match(/^--[A-Za-z0-9-]+/);
    if (varCall) {
      pushToken(tokens, 'attr', varCall[0]);
      i += varCall[0].length;
      continue;
    }
    const selector = line.slice(i).match(/^[.#][A-Za-z_][A-Za-z0-9_-]*/);
    if (selector) {
      pushToken(tokens, 'type', selector[0]);
      i += selector[0].length;
      continue;
    }
    pushToken(tokens, 'plain', ch);
    i += 1;
  }
  return tokens;
}

function tokenizeMarkdownLine(line, state) {
  const tokens = [];
  if (/^\s*```/.test(line)) {
    state.inFence = !state.inFence;
    pushToken(tokens, 'comment', line);
    return tokens;
  }
  if (state.inFence) {
    pushToken(tokens, 'string', line);
    return tokens;
  }
  if (/^\s{0,3}#{1,6}\s/.test(line)) {
    pushToken(tokens, 'heading', line);
    return tokens;
  }
  if (/^\s*>\s?/.test(line)) {
    pushToken(tokens, 'comment', line);
    return tokens;
  }
  const listMatch = line.match(/^(\s*(?:[-*+]|\d+\.)\s+)(.*)$/);
  let rest = line;
  if (listMatch) {
    pushToken(tokens, 'keyword', listMatch[1]);
    rest = listMatch[2];
  }
  let i = 0;
  while (i < rest.length) {
    if (rest[i] === '`') {
      const end = rest.indexOf('`', i + 1);
      if (end !== -1) {
        pushToken(tokens, 'string', rest.slice(i, end + 1));
        i = end + 1;
        continue;
      }
    }
    if (rest.startsWith('**', i)) {
      const end = rest.indexOf('**', i + 2);
      if (end !== -1) {
        pushToken(tokens, 'keyword', rest.slice(i, end + 2));
        i = end + 2;
        continue;
      }
    }
    pushToken(tokens, 'plain', rest[i]);
    i += 1;
  }
  return tokens;
}

function tokenizeYamlLine(line) {
  const tokens = [];
  const trimmed = line.trimStart();
  if (trimmed.startsWith('#')) {
    pushToken(tokens, 'comment', line);
    return tokens;
  }
  if (/^\s*\[[^\]]+\]\s*$/.test(line)) {
    pushToken(tokens, 'heading', line);
    return tokens;
  }
  const kvMatch = line.match(/^(\s*(?:-\s+)?)([A-Za-z0-9_.-]+)(\s*[:=]\s*)(.*)$/);
  if (kvMatch) {
    pushToken(tokens, 'operator', kvMatch[1]);
    pushToken(tokens, 'property', kvMatch[2]);
    pushToken(tokens, 'operator', kvMatch[3]);
    const val = kvMatch[4];
    if (/^(?:true|false|null|~)\b/i.test(val)) {
      pushToken(tokens, 'constant', val);
    } else if (/^-?\d+(?:\.\d+)?$/.test(val.trim())) {
      pushToken(tokens, 'number', val);
    } else if (/^["']/.test(val.trim())) {
      pushToken(tokens, 'string', val);
    } else {
      pushToken(tokens, 'plain', val);
    }
    return tokens;
  }
  pushToken(tokens, 'plain', line);
  return tokens;
}

function tokenizeCodeLine(line, spec, state) {
  const tokens = [];
  let i = 0;
  const n = line.length;

  while (i < n) {
    if (state.inBlockComment) {
      const end = line.indexOf('*/', i);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 2));
      state.inBlockComment = false;
      i = end + 2;
      continue;
    }

    if (state.tripleQuote) {
      const end = line.indexOf(state.tripleQuote, i);
      if (end === -1) {
        pushToken(tokens, 'string', line.slice(i));
        break;
      }
      pushToken(tokens, 'string', line.slice(i, end + 3));
      state.tripleQuote = null;
      i = end + 3;
      continue;
    }

    const ch = line[i];
    if (ch === ' ' || ch === '\t') {
      let j = i + 1;
      while (j < n && (line[j] === ' ' || line[j] === '\t')) j += 1;
      pushToken(tokens, 'plain', line.slice(i, j));
      i = j;
      continue;
    }

    if (spec.lineComment && line.startsWith(spec.lineComment, i)) {
      pushToken(tokens, 'comment', line.slice(i));
      break;
    }

    if (spec.blockComment && line.startsWith('/*', i)) {
      const end = line.indexOf('*/', i + 2);
      if (end === -1) {
        pushToken(tokens, 'comment', line.slice(i));
        state.inBlockComment = true;
        break;
      }
      pushToken(tokens, 'comment', line.slice(i, end + 2));
      i = end + 2;
      continue;
    }

    if (spec.tripleQuotes && (line.startsWith('"""', i) || line.startsWith("'''", i))) {
      const delim = line.slice(i, i + 3);
      const end = line.indexOf(delim, i + 3);
      if (end === -1) {
        state.tripleQuote = delim;
        pushToken(tokens, 'string', line.slice(i));
        break;
      }
      pushToken(tokens, 'string', line.slice(i, end + 3));
      i = end + 3;
      continue;
    }

    if (
      ch === '"' ||
      ch === "'" ||
      (ch === '`' && (spec.templateStrings || spec.backtickRaw))
    ) {
      let j = i + 1;
      while (j < n) {
        if (line[j] === '\\' && ch !== '`') {
          j += 2;
          continue;
        }
        if (line[j] === ch) {
          j += 1;
          break;
        }
        j += 1;
      }
      pushToken(tokens, 'string', line.slice(i, j));
      i = j;
      continue;
    }

    if (spec.decorators && ch === '@') {
      const decMatch = line.slice(i).match(/^@[A-Za-z_][A-Za-z0-9_.]*/);
      if (decMatch) {
        pushToken(tokens, 'decorator', decMatch[0]);
        i += decMatch[0].length;
        continue;
      }
    }

    if (ch === '$' && spec === LANGUAGE_SPECS.bash) {
      const varMatch = line.slice(i).match(/^\$(?:\{[A-Za-z0-9_@#?*!-]+\}|[A-Za-z0-9_@#?*!-]+)/);
      if (varMatch) {
        pushToken(tokens, 'property', varMatch[0]);
        i += varMatch[0].length;
        continue;
      }
    }

    if (ch >= '0' && ch <= '9') {
      const numMatch = line.slice(i).match(/^(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)/);
      if (numMatch) {
        pushToken(tokens, 'number', numMatch[0]);
        i += numMatch[0].length;
        continue;
      }
    }

    if (/[A-Za-z_]/.test(ch)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(line[j])) j += 1;
      const word = line.slice(i, j);
      const lookup = spec.caseInsensitive ? word.toUpperCase() : word;
      if (spec.control && spec.control.has(lookup)) {
        pushToken(tokens, 'control', word);
      } else if (spec.keywords && spec.keywords.has(lookup)) {
        pushToken(tokens, 'keyword', word);
      } else if (spec.constants && spec.constants.has(lookup)) {
        pushToken(tokens, 'constant', word);
      } else if (spec.builtins && spec.builtins.has(lookup)) {
        pushToken(tokens, 'builtin', word);
      } else if (line[j] === '(') {
        pushToken(tokens, 'function', word);
      } else if (/^[A-Z][A-Za-z0-9_]*$/.test(word) && word.length > 1) {
        pushToken(tokens, 'type', word);
      } else {
        pushToken(tokens, 'plain', word);
      }
      i = j;
      continue;
    }

    pushToken(tokens, 'operator', ch);
    i += 1;
  }

  return tokens;
}

/**
 * Tokenizes source code into per-line arrays of `{ type, text }` tokens.
 */
export function tokenize(code, language = 'plaintext') {
  const text = String(code ?? '');
  const lines = text.split('\n');
  const lang = detectLanguage('', language);
  const spec = LANGUAGE_SPECS[lang] || null;
  const state = { inBlockComment: false, inComment: false, tripleQuote: null, inFence: false };
  const tooLarge = text.length > MAX_HIGHLIGHT_CHARS || lines.length > MAX_HIGHLIGHT_LINES;

  const result = [];
  for (let idx = 0; idx < lines.length; idx += 1) {
    const line = lines[idx];
    if (tooLarge || lang === 'plaintext' || line.length === 0) {
      result.push(line ? [{ type: 'plain', text: line }] : []);
    } else if (lang === 'json') {
      result.push(tokenizeJsonLine(line));
    } else if (lang === 'html') {
      result.push(tokenizeHtmlLine(line, state));
    } else if (lang === 'css') {
      result.push(tokenizeCssLine(line, state));
    } else if (lang === 'markdown') {
      result.push(tokenizeMarkdownLine(line, state));
    } else if (lang === 'yaml') {
      result.push(tokenizeYamlLine(line));
    } else if (spec) {
      result.push(tokenizeCodeLine(line, spec, state));
    } else {
      result.push([{ type: 'plain', text: line }]);
    }
  }
  return result;
}

/**
 * Renders highlighted code safely into a DOM container without HTML string injection.
 */
export function renderHighlightedCode(container, code, language = 'plaintext') {
  if (!container || typeof document === 'undefined') return;
  const tokenizedLines = tokenize(code, language);
  const fragment = document.createDocumentFragment();

  for (let i = 0; i < tokenizedLines.length; i += 1) {
    const lineTokens = tokenizedLines[i];
    for (let j = 0; j < lineTokens.length; j += 1) {
      const tok = lineTokens[j];
      if (tok.type === 'plain') {
        fragment.appendChild(document.createTextNode(tok.text));
      } else {
        const span = document.createElement('span');
        span.className = `tok-${tok.type}`;
        span.textContent = tok.text;
        fragment.appendChild(span);
      }
    }
    if (i < tokenizedLines.length - 1) {
      fragment.appendChild(document.createTextNode('\n'));
    }
  }
  // Trailing newline ensures cursor on empty last line aligns cleanly with textarea.
  fragment.appendChild(document.createTextNode('\n'));
  container.replaceChildren(...[fragment].filter(Boolean));
}

/**
 * Parses a unified diff string into structured rows suitable for Unified and Side-by-Side views.
 */
export function parseUnifiedDiff(diffText) {
  const raw = String(diffText || '');
  if (!raw.trim()) {
    return { unified: [], sideBySide: [], additions: 0, deletions: 0 };
  }
  const lines = raw.replace(/\r\n/g, '\n').split('\n');
  const unified = [];
  const sideBySide = [];
  let oldLine = 0;
  let newLine = 0;
  let additions = 0;
  let deletions = 0;
  let pendingDel = [];
  let pendingAdd = [];

  function flushPending() {
    const count = Math.max(pendingDel.length, pendingAdd.length);
    for (let k = 0; k < count; k += 1) {
      sideBySide.push({
        left: pendingDel[k] || null,
        right: pendingAdd[k] || null,
      });
    }
    pendingDel = [];
    pendingAdd = [];
  }

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (line.startsWith('@@')) {
      flushPending();
      const match = line.match(/@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (match) {
        oldLine = Number.parseInt(match[1], 10);
        newLine = Number.parseInt(match[2], 10);
      }
      unified.push({ kind: 'hunk', oldNo: '', newNo: '', text: line });
      sideBySide.push({
        hunk: line,
        left: null,
        right: null,
      });
      continue;
    }
    if (
      line.startsWith('diff --git') ||
      line.startsWith('index ') ||
      line.startsWith('--- ') ||
      line.startsWith('+++ ')
    ) {
      flushPending();
      unified.push({ kind: 'meta', oldNo: '', newNo: '', text: line });
      continue;
    }
    if (line.startsWith('-')) {
      const entry = { kind: 'del', lineNo: oldLine, text: line.slice(1) };
      unified.push({ kind: 'del', oldNo: oldLine, newNo: '', text: line.slice(1) });
      pendingDel.push(entry);
      oldLine += 1;
      deletions += 1;
      continue;
    }
    if (line.startsWith('+')) {
      const entry = { kind: 'add', lineNo: newLine, text: line.slice(1) };
      unified.push({ kind: 'add', oldNo: '', newNo: newLine, text: line.slice(1) });
      pendingAdd.push(entry);
      newLine += 1;
      additions += 1;
      continue;
    }
    if (line.startsWith(' ')) {
      flushPending();
      const content = line.slice(1);
      unified.push({ kind: 'ctx', oldNo: oldLine, newNo: newLine, text: content });
      sideBySide.push({
        left: { kind: 'ctx', lineNo: oldLine, text: content },
        right: { kind: 'ctx', lineNo: newLine, text: content },
      });
      oldLine += 1;
      newLine += 1;
      continue;
    }
    if (line.startsWith('\\')) {
      flushPending();
      unified.push({ kind: 'meta', oldNo: '', newNo: '', text: line });
    }
  }
  flushPending();
  return { unified, sideBySide, additions, deletions };
}

/**
 * Computes a bounded LCS line diff between two strings for live local-vs-disk comparison.
 */
export function computeLineDiff(oldText, newText) {
  const a = String(oldText ?? '').replace(/\r\n/g, '\n').split('\n');
  const b = String(newText ?? '').replace(/\r\n/g, '\n').split('\n');
  if (a.length === b.length && a.every((line, idx) => line === b[idx])) {
    return { unified: [], sideBySide: [], additions: 0, deletions: 0 };
  }

  // Trim common prefix and suffix to keep DP matrix small and instant.
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) {
    start += 1;
  }
  let endA = a.length - 1;
  let endB = b.length - 1;
  while (endA >= start && endB >= start && a[endA] === b[endB]) {
    endA -= 1;
    endB -= 1;
  }

  const midA = a.slice(start, endA + 1);
  const midB = b.slice(start, endB + 1);
  const ops = [];

  for (let i = 0; i < start; i += 1) {
    ops.push({ kind: 'ctx', oldNo: i + 1, newNo: i + 1, text: a[i] });
  }

  // Use LCS DP when bounded, otherwise fallback to clean block replacement.
  if (midA.length * midB.length <= 250000) {
    const m = midA.length;
    const n = midB.length;
    const dp = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
    for (let i = m - 1; i >= 0; i -= 1) {
      for (let j = n - 1; j >= 0; j -= 1) {
        if (midA[i] === midB[j]) {
          dp[i][j] = dp[i + 1][j + 1] + 1;
        } else {
          dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
        }
      }
    }
    let i = 0;
    let j = 0;
    while (i < m && j < n) {
      if (midA[i] === midB[j]) {
        ops.push({ kind: 'ctx', oldNo: start + i + 1, newNo: start + j + 1, text: midA[i] });
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        ops.push({ kind: 'del', oldNo: start + i + 1, newNo: '', text: midA[i] });
        i += 1;
      } else {
        ops.push({ kind: 'add', oldNo: '', newNo: start + j + 1, text: midB[j] });
        j += 1;
      }
    }
    while (i < m) {
      ops.push({ kind: 'del', oldNo: start + i + 1, newNo: '', text: midA[i] });
      i += 1;
    }
    while (j < n) {
      ops.push({ kind: 'add', oldNo: '', newNo: start + j + 1, text: midB[j] });
      j += 1;
    }
  } else {
    for (let i = 0; i < midA.length; i += 1) {
      ops.push({ kind: 'del', oldNo: start + i + 1, newNo: '', text: midA[i] });
    }
    for (let j = 0; j < midB.length; j += 1) {
      ops.push({ kind: 'add', oldNo: '', newNo: start + j + 1, text: midB[j] });
    }
  }

  for (let i = endA + 1, j = endB + 1; i < a.length; i += 1, j += 1) {
    ops.push({ kind: 'ctx', oldNo: i + 1, newNo: j + 1, text: a[i] });
  }

  const sideBySide = [];
  let pendingDel = [];
  let pendingAdd = [];
  let additions = 0;
  let deletions = 0;

  function flushPending() {
    const count = Math.max(pendingDel.length, pendingAdd.length);
    for (let k = 0; k < count; k += 1) {
      sideBySide.push({ left: pendingDel[k] || null, right: pendingAdd[k] || null });
    }
    pendingDel = [];
    pendingAdd = [];
  }

  for (let k = 0; k < ops.length; k += 1) {
    const op = ops[k];
    if (op.kind === 'del') {
      deletions += 1;
      pendingDel.push({ kind: 'del', lineNo: op.oldNo, text: op.text });
    } else if (op.kind === 'add') {
      additions += 1;
      pendingAdd.push({ kind: 'add', lineNo: op.newNo, text: op.text });
    } else {
      flushPending();
      sideBySide.push({
        left: { kind: 'ctx', lineNo: op.oldNo, text: op.text },
        right: { kind: 'ctx', lineNo: op.newNo, text: op.text },
      });
    }
  }
  flushPending();

  return { unified: ops, sideBySide, additions, deletions };
}
