/**
 * Shareable ESLint v9 Flat Config plugin & preset for Crenet Governance code standards.
 *
 * Usage in a host repository's `eslint.config.mjs`:
 *   import crenetCodeStandards from './governance/configs/eslint.code-standards.mjs';
 *   export default [...crenetCodeStandards];
 */

const DECLARATION_RE = /\.d\.[cm]?ts$/i;
const TEST_FILE_RE = /(?:^|\/)(?:tests?|__tests__|__mocks__|e2e)\/|\.(?:test|spec)\.[cm]?[jt]sx?$/i;
const MAGIC_LITERAL_RE = /^[A-Za-z][A-Za-z0-9_.-]{2,63}$/;
const PLUGIN_NAME = 'crenet-governance';
const NO_STRING_LITERAL_UNION_RULE_NAME = 'no-string-literal-union';
const NO_MAGIC_STRING_LITERAL_RULE_NAME = 'no-magic-string-literal';
const TYPEOF_OPERATOR = 'typeof';
const TYPEOF_LITERALS = new Set([
  'string',
  'number',
  'boolean',
  'object',
  'function',
  'undefined',
  'symbol',
  'bigint',
]);
const EQUALITY_OPERATORS = new Set(['===', '!==', '==', '!==', '!=']);
const ARRAY_LOOKUP_METHODS = new Set(['includes', 'indexOf']);
const GET_METHOD_NAME = 'get';
const SET_CONSTRUCTOR_NAME = 'Set';
const MIN_REPEATED_COMPARISONS = 2;
const MIN_DISTINCT_BRANCH_LITERALS = 2;
const MIN_INLINE_COLLECTION_ITEMS = 3;
const MIN_DICT_KEY_FUNCTIONS = 2;
const MIN_DICT_KEY_TOTAL = 3;
const MODULE_SCOPE_KEY = '<module>';
const AST_NODE_TYPES = Object.freeze({
  ArrayExpression: 'ArrayExpression',
  Identifier: 'Identifier',
  Literal: 'Literal',
  MemberExpression: 'MemberExpression',
  TemplateLiteral: 'TemplateLiteral',
  TSLiteralType: 'TSLiteralType',
  TSNullKeyword: 'TSNullKeyword',
  TSParenthesizedType: 'TSParenthesizedType',
  TSUndefinedKeyword: 'TSUndefinedKeyword',
  TSUnionType: 'TSUnionType',
  UnaryExpression: 'UnaryExpression',
});

function unwrapParens(node) {
  let cur = node;
  while (cur && cur.type === AST_NODE_TYPES.TSParenthesizedType) {
    cur = cur.typeAnnotation;
  }
  return cur;
}

function isStaticStringLiteral(node) {
  let cur = unwrapParens(node);
  if (!cur) return false;
  if (cur.type === AST_NODE_TYPES.TSLiteralType) {
    cur = cur.literal;
  }
  if (!cur) return false;
  if (cur.type === AST_NODE_TYPES.Literal && typeof cur.value === 'string') return true;
  if (cur.type === AST_NODE_TYPES.TemplateLiteral && (!cur.expressions || cur.expressions.length === 0)) return true;
  return false;
}

function collectUnionMembers(node, out = []) {
  const cur = unwrapParens(node);
  if (!cur || cur.type !== AST_NODE_TYPES.TSUnionType || !Array.isArray(cur.types)) return null;
  for (const member of cur.types) {
    const unwrapped = unwrapParens(member);
    if (unwrapped && unwrapped.type === AST_NODE_TYPES.TSUnionType) {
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
            (member.type === AST_NODE_TYPES.TSNullKeyword || member.type === AST_NODE_TYPES.TSUndefinedKeyword)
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

export const noMagicStringLiteralRule = {
  meta: {
    type: 'suggestion',
    docs: {
      description:
        'Flag repeated magic string comparisons, multi-branch string dispatch, inline string collections in functions, and repeated string dict-key lookups.',
    },
    schema: [],
    messages: {
      repeatedComparison:
        "Magic string literal '{{value}}' is compared {{count}} times. Define an `as const` enum object and reference it.",
      multiBranch:
        "Variable '{{subject}}' is compared against {{count}} magic string literals ({{sample}}). Define an `as const` enum object.",
      inlineCollection:
        "Inline collection of {{count}} magic string literals ({{sample}}) inside a function. Hoist to a module-level constant or enum.",
      repeatedKey:
        "String key '{{value}}' is accessed {{count}} times across {{fns}} function(s). Hoist to a module-level constant.",
    },
  },
  create(context) {
    const filename = context.filename || context.getFilename?.() || '';
    if (DECLARATION_RE.test(filename) || TEST_FILE_RE.test(filename)) {
      return {};
    }

    const fnStack = [];
    const compLits = new Map();
    const compSubjs = new Map();
    const inlineColls = [];
    const dictKeys = new Map();

    const curFn = () => (fnStack.length > 0 ? fnStack[fnStack.length - 1] : MODULE_SCOPE_KEY);
    const isMagic = (v) => typeof v === 'string' && MAGIC_LITERAL_RE.test(v);
    const recordMapList = (map, key, item) => {
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(item);
    };
    const isTypeofNode = (n) =>
      n && n.type === AST_NODE_TYPES.UnaryExpression && n.operator === TYPEOF_OPERATOR;
    const isStringArray = (node) =>
      node &&
      node.type === AST_NODE_TYPES.ArrayExpression &&
      Array.isArray(node.elements) &&
      node.elements.length >= MIN_INLINE_COLLECTION_ITEMS &&
      node.elements.every((el) => el && el.type === AST_NODE_TYPES.Literal && isMagic(el.value));

    const subjName = (node) => {
      if (!node) return null;
      if (node.type === AST_NODE_TYPES.Identifier) return node.name;
      if (
        node.type === AST_NODE_TYPES.MemberExpression &&
        !node.computed &&
        node.object?.type === AST_NODE_TYPES.Identifier &&
        node.property?.type === AST_NODE_TYPES.Identifier
      ) {
        return `${node.object.name}.${node.property.name}`;
      }
      return null;
    };

    const enterFn = (node) => fnStack.push(`${curFn()}:${node.loc?.start?.line ?? fnStack.length}`);
    const exitFn = () => fnStack.pop();

    return {
      FunctionDeclaration: enterFn,
      'FunctionDeclaration:exit': exitFn,
      FunctionExpression: enterFn,
      'FunctionExpression:exit': exitFn,
      ArrowFunctionExpression: enterFn,
      'ArrowFunctionExpression:exit': exitFn,

      BinaryExpression(node) {
        if (!EQUALITY_OPERATORS.has(node.operator)) return;
        for (const [subj, lit] of [
          [node.left, node.right],
          [node.right, node.left],
        ]) {
          if (lit && lit.type === AST_NODE_TYPES.Literal && isMagic(lit.value)) {
            if (TYPEOF_LITERALS.has(lit.value) && isTypeofNode(subj)) continue;
            recordMapList(compLits, lit.value, lit);
            const name = subjName(subj);
            if (name) {
              const mapKey = `${curFn()}::${name}`;
              if (!compSubjs.has(mapKey)) compSubjs.set(mapKey, { name, lits: new Map() });
              recordMapList(compSubjs.get(mapKey).lits, lit.value, lit);
            }
          }
        }
      },

      SwitchStatement(node) {
        const name = subjName(node.discriminant);
        for (const swCase of node.cases || []) {
          const test = swCase.test;
          if (test && test.type === AST_NODE_TYPES.Literal && isMagic(test.value)) {
            recordMapList(compLits, test.value, test);
            if (name) {
              const mapKey = `${curFn()}::${name}`;
              if (!compSubjs.has(mapKey)) compSubjs.set(mapKey, { name, lits: new Map() });
              recordMapList(compSubjs.get(mapKey).lits, test.value, test);
            }
          }
        }
      },

      ForOfStatement(node) {
        if (isStringArray(node.right)) {
          inlineColls.push(node.right);
        }
      },

      NewExpression(node) {
        if (
          fnStack.length > 0 &&
          node.callee?.type === AST_NODE_TYPES.Identifier &&
          node.callee.name === SET_CONSTRUCTOR_NAME &&
          node.arguments?.length === 1 &&
          isStringArray(node.arguments[0])
        ) {
          inlineColls.push(node.arguments[0]);
        }
      },

      CallExpression(node) {
        const callee = node.callee;
        if (!callee || callee.type !== AST_NODE_TYPES.MemberExpression) return;
        const prop = callee.property;
        if (prop?.type !== AST_NODE_TYPES.Identifier) return;
        if (ARRAY_LOOKUP_METHODS.has(prop.name) && isStringArray(callee.object)) {
          inlineColls.push(callee.object);
        }
        if (prop.name === GET_METHOD_NAME && node.arguments?.length > 0) {
          const arg0 = node.arguments[0];
          if (arg0 && arg0.type === AST_NODE_TYPES.Literal && isMagic(arg0.value)) {
            recordMapList(dictKeys, arg0.value, { fn: curFn(), node: arg0 });
          }
        }
      },

      MemberExpression(node) {
        if (
          fnStack.length > 0 &&
          node.computed &&
          node.property?.type === AST_NODE_TYPES.Literal &&
          isMagic(node.property.value)
        ) {
          recordMapList(dictKeys, node.property.value, { fn: curFn(), node: node.property });
        }
      },

      'Program:exit'() {
        for (const [value, nodes] of compLits.entries()) {
          if (nodes.length >= MIN_REPEATED_COMPARISONS) {
            context.report({
              node: nodes[0],
              messageId: 'repeatedComparison',
              data: { value, count: nodes.length },
            });
          }
        }
        for (const entry of compSubjs.values()) {
          if (entry.lits.size >= MIN_DISTINCT_BRANCH_LITERALS) {
            const firstNodes = Array.from(entry.lits.values())[0];
            const sample = Array.from(entry.lits.keys())
              .slice(0, 4)
              .map((k) => `'${k}'`)
              .join(', ');
            context.report({
              node: firstNodes[0],
              messageId: 'multiBranch',
              data: { subject: entry.name, count: entry.lits.size, sample },
            });
          }
        }
        for (const arrNode of inlineColls) {
          const sample = arrNode.elements
            .slice(0, 4)
            .map((el) => `'${el.value}'`)
            .join(', ');
          context.report({
            node: arrNode,
            messageId: 'inlineCollection',
            data: { count: arrNode.elements.length, sample },
          });
        }
        for (const [value, occs] of dictKeys.entries()) {
          const distinctFns = new Set(occs.map((o) => o.fn));
          if (distinctFns.size >= MIN_DICT_KEY_FUNCTIONS || occs.length >= MIN_DICT_KEY_TOTAL) {
            context.report({
              node: occs[0].node,
              messageId: 'repeatedKey',
              data: { value, count: occs.length, fns: distinctFns.size },
            });
          }
        }
      },
    };
  },
};

export const crenetGovernancePlugin = {
  rules: {
    [NO_STRING_LITERAL_UNION_RULE_NAME]: noStringLiteralUnionRule,
    [NO_MAGIC_STRING_LITERAL_RULE_NAME]: noMagicStringLiteralRule,
  },
};

export const crenetCodeStandardsRules = {
  [`${PLUGIN_NAME}/${NO_STRING_LITERAL_UNION_RULE_NAME}`]: 'error',
  [`${PLUGIN_NAME}/${NO_MAGIC_STRING_LITERAL_RULE_NAME}`]: 'error',
};

export default [
  {
    plugins: {
      [PLUGIN_NAME]: crenetGovernancePlugin,
    },
    rules: crenetCodeStandardsRules,
  },
];
