/**
 * Shareable ESLint v9 Flat Config plugin & preset for Crenet Governance code standards.
 *
 * Usage in a host repository's `eslint.config.mjs`:
 *   import crenetCodeStandards from './governance/configs/eslint.code-standards.mjs';
 *   export default [...crenetCodeStandards];
 */

const DECLARATION_RE = /\.d\.[cm]?ts$/i;

function unwrapParens(node) {
  let cur = node;
  while (cur && cur.type === 'TSParenthesizedType') {
    cur = cur.typeAnnotation;
  }
  return cur;
}

function isStaticStringLiteral(node) {
  let cur = unwrapParens(node);
  if (!cur) return false;
  if (cur.type === 'TSLiteralType') {
    cur = cur.literal;
  }
  if (!cur) return false;
  if (cur.type === 'Literal' && typeof cur.value === 'string') return true;
  if (cur.type === 'TemplateLiteral' && (!cur.expressions || cur.expressions.length === 0)) return true;
  return false;
}

function collectUnionMembers(node, out = []) {
  const cur = unwrapParens(node);
  if (!cur || cur.type !== 'TSUnionType' || !Array.isArray(cur.types)) return null;
  for (const member of cur.types) {
    const unwrapped = unwrapParens(member);
    if (unwrapped && unwrapped.type === 'TSUnionType') {
      if (!collectUnionMembers(unwrapped, out)) return null;
    } else {
      out.push(unwrapped);
    }
  }
  return out;
}

function isInsideAmbientScope(node, context) {
  if (node.declare === true) return true;
  const ancestors =
    context.sourceCode?.getAncestors?.(node) ||
    context.getAncestors?.() ||
    [];
  for (const anc of ancestors) {
    if (anc && anc.declare === true) return true;
  }
  let parent = node.parent;
  while (parent) {
    if (parent.declare === true) return true;
    parent = parent.parent;
  }
  return false;
}

export const noStringLiteralUnionRule = {
  meta: {
    type: 'problem',
    docs: {
      description:
        'Disallow bare TypeScript string-literal union type aliases without a backing runtime POJO enum (`as const`).',
    },
    schema: [],
    messages: {
      bareStringUnion:
        "Bare string-literal union type '{{name}}' is prohibited (erased at runtime). Define a runtime POJO enum (`as const` object + `typeof {{name}}[keyof typeof {{name}}]`).",
    },
  },
  create(context) {
    const filename = context.filename || context.getFilename?.() || '';
    if (DECLARATION_RE.test(filename)) {
      return {};
    }
    return {
      TSTypeAliasDeclaration(node) {
        if (isInsideAmbientScope(node, context)) return;

        const members = collectUnionMembers(node.typeAnnotation);
        if (!members) return;

        let stringCount = 0;
        for (const member of members) {
          if (isStaticStringLiteral(member)) {
            stringCount += 1;
          } else if (
            member &&
            (member.type === 'TSNullKeyword' || member.type === 'TSUndefinedKeyword')
          ) {
            continue;
          } else {
            return;
          }
        }

        if (stringCount >= 2) {
          context.report({
            node,
            messageId: 'bareStringUnion',
            data: { name: node.id?.name || 'unknown' },
          });
        }
      },
    };
  },
};

export const crenetGovernancePlugin = {
  rules: {
    'no-string-literal-union': noStringLiteralUnionRule,
  },
};

export const crenetCodeStandardsRules = {
  'crenet-governance/no-string-literal-union': 'error',
};

export default [
  {
    plugins: {
      'crenet-governance': crenetGovernancePlugin,
    },
    rules: crenetCodeStandardsRules,
  },
];
