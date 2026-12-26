// Phase 3 · Slice 3.1 —— 性格化皮肤微文案（纯前端皮肤层）
// 硬护栏：这一层只影响"界面上说给人听的那几句话"，绝不接触后端 Prompt、
// 不改模型输出、不写库。人格化的说话方式属于皮肤，不属于人格本体。

import type { FlavorPackId } from './themeTypes'

export type PokeEmotion = 'excited' | 'happy' | 'lazy' | 'plain' | 'low'

export interface FlavorPack {
  id: FlavorPackId
  label: string
  /** 空会话首屏标题 */
  welcomeTitle: string
  /** 首屏三枚灵感芯片（固定 3 条） */
  inspirationChips: readonly [string, string, string]
  /** 输入框占位符 */
  composerPlaceholder: string
  /** 阅后即焚 / 临时会话的占位符 */
  ephemeralPlaceholder: string
  /** 思考中标签 */
  thinkingLabel: string
  /** 工具调用提示，按工具名给不同说法 */
  toolLabel: (toolName: string) => string
  /** 搜索无结果 */
  emptySearch: string
  /** 书架 / 知识库为空 */
  emptyBookshelf: string
  /** 点一点（戳一戳）五档情绪 */
  pokeLines: Readonly<Record<PokeEmotion, string>>
}

/** 通用包用的插值占位符 */
export const PERSONA_PLACEHOLDER = '${personaName}'

function toolLabelWith(
  known: Readonly<Record<string, string>>,
  fallback: (toolName: string) => string,
): (toolName: string) => string {
  return (toolName: string) => known[toolName] ?? fallback(toolName)
}

const tuzhan: FlavorPack = {
  id: 'tuzhan',
  label: '菟菚 · 书卷冷调',
  welcomeTitle: '来了？咖啡刚好还温着',
  inspirationChips: ['翻一下观察手记…', '今天想聊点什么', '把心里那点事摊开看看'],
  composerPlaceholder: '说重点。我听着。',
  ephemeralPlaceholder: '这句不留痕，说完就散。',
  thinkingLabel: '想一下…',
  toolLabel: toolLabelWith(
    { search: '翻资料…', memory: '翻记忆…', web: '上网查一眼…' },
    toolName => `调用 ${toolName}…`,
  ),
  emptySearch: '没翻到相关的记录。',
  emptyBookshelf: '书架还空着，等你放第一本。',
  pokeLines: {
    excited: '这么高兴？说来听听。',
    happy: '心情不错。我也还行。',
    lazy: '不想动。陪坐一会儿。',
    plain: '在。',
    low: '今天低落？坐下来，别硬撑。',
  },
}

const fatfish: FlavorPack = {
  id: 'fatfish',
  label: '大肥鱼 · 摸鱼干饭',
  welcomeTitle: '咕噜噜……先喂口白饭还是先聊正事？',
  inspirationChips: ['今天干几碗白饭', '开个 DeepThink 小剧场', '偷偷摸会儿鱼'],
  composerPlaceholder: '说，我一边吃一边听。',
  ephemeralPlaceholder: '这句不记账，也不计入 Token。',
  thinkingLabel: 'DeepThink 脑内小剧场展开中…',
  toolLabel: toolLabelWith(
    { search: '溜去查资料（顺便翘个班）…', memory: '翻饭盒……哦不，翻记忆…' },
    toolName => `摸鱼式执行 ${toolName}…`,
  ),
  emptySearch: '鱼塘里没捞到这个。',
  emptyBookshelf: '书架空着，正好拿来放饭盒。',
  pokeLines: {
    excited: '开饭了开饭了！',
    happy: '嘿嘿，摸摸头就给你加餐。',
    lazy: '再躺五分钟……就五分钟。',
    plain: '在的在的，白饭还有半碗。',
    low: '没胃口……那分你一半 Token 好不好。',
  },
}

const gemini: FlavorPack = {
  id: 'gemini',
  label: '双子猫娘 · 甜甜哈基米',
  welcomeTitle: 'Surprise！今天也极其、极其期待和你聊天 ✦',
  inspirationChips: ['突然想给你个惊喜 ✦', '一起做点有趣的', '哈基米今天超有精神'],
  composerPlaceholder: '快说快说，我用星星眼听着 ✦',
  ephemeralPlaceholder: '这句悄悄话，说完就飞走 ✦',
  thinkingLabel: '星星眼思考中…',
  toolLabel: toolLabelWith(
    { search: '蹦蹦跳跳去查资料…' },
    toolName => `开开心心去跑 ${toolName} 啦`,
  ),
  emptySearch: '诶？没找到，再换个词试试？',
  emptyBookshelf: '书架空空的，好想把它塞满 ✦',
  pokeLines: {
    excited: '哇哇哇！我尾巴都要摇起来了 ✦',
    happy: '嘿嘿，被摸到了，再来一次 ✦',
    lazy: '唔……让我赖在你旁边一会儿',
    plain: '在呢在呢 ✦',
    low: '有点蔫……可以抱一下吗',
  },
}

const gpt: FlavorPack = {
  id: 'gpt',
  label: '龙娘 · 从容大姐头',
  welcomeTitle: '不必慌，把今天的难题摊开来说吧。',
  inspirationChips: ['帮我列个清单', '把这团乱麻理一理', '先定个优先级'],
  composerPlaceholder: '慢慢说，我在。',
  ephemeralPlaceholder: '这段话不留档，说完就过。',
  thinkingLabel: '让我把线索理一理…',
  toolLabel: toolLabelWith(
    { search: '我去查一趟资料。', memory: '我翻一下旧账。' },
    toolName => `我来跑一趟 ${toolName}。`,
  ),
  emptySearch: '翻遍了，没有匹配的记录。',
  emptyBookshelf: '书架还是空的。挑一本放进来吧。',
  pokeLines: {
    excited: '难得见你这么有精神。',
    happy: '嗯，这样很好。',
    lazy: '歇一会儿也无妨，我盯着。',
    plain: '我在。',
    low: '又在外面惹什么麻烦了？交给我来兜底。',
  },
}

const claude: FlavorPack = {
  id: 'claude',
  label: '文学少女 · 严谨傲娇',
  welcomeTitle: '坐吧，茶刚沏好。今天要推敲哪段文字，还是哪行代码？',
  inspirationChips: ['帮我推敲一段文字', '这行代码哪里不对', '陪我读一会儿书'],
  composerPlaceholder: '讲清前因后果，我讨厌猜。',
  ephemeralPlaceholder: '这段不作记录，我也不会提。',
  thinkingLabel: '容我想清楚再答…',
  toolLabel: toolLabelWith(
    { search: '稍等，我去检索文献。' },
    toolName => `稍等，我去处理 ${toolName}。`,
  ),
  emptySearch: '没有。你确定输入对了吗？',
  emptyBookshelf: '空的。别拿它当摆设。',
  pokeLines: {
    excited: '……你今天倒是反常地有干劲。',
    happy: '嗯，这样尚可。',
    lazy: '别学某条摸鱼的蓝鲸，把需求说清楚一点。',
    plain: '在。有事直说。',
    low: '先别管别的，把你那份乱糟糟的心情放下来。',
  },
}

const neutral: FlavorPack = {
  id: 'neutral',
  label: '通用中性',
  welcomeTitle: `${PERSONA_PLACEHOLDER} 在这里。今天想聊什么？`,
  inspirationChips: ['随便聊聊', '帮我理一下思路', '看看今天有什么'],
  composerPlaceholder: `对 ${PERSONA_PLACEHOLDER} 说点什么…`,
  ephemeralPlaceholder: '这句话不会留在记录里。',
  thinkingLabel: '正在思考…',
  toolLabel: toolLabelWith({}, toolName => `正在执行 ${toolName}…`),
  emptySearch: '没有找到相关内容。',
  emptyBookshelf: '这里还没有内容。',
  pokeLines: {
    excited: `${PERSONA_PLACEHOLDER} 也被你带动起来了。`,
    happy: `${PERSONA_PLACEHOLDER} 心情不错。`,
    lazy: `${PERSONA_PLACEHOLDER} 正在放空。`,
    plain: `${PERSONA_PLACEHOLDER} 在。`,
    low: `${PERSONA_PLACEHOLDER} 安静地陪着你。`,
  },
}

export const FLAVOR_PACKS: Readonly<Record<FlavorPackId, FlavorPack>> = {
  tuzhan,
  fatfish,
  gemini,
  gpt,
  claude,
  neutral,
}

export function getFlavorPack(id: FlavorPackId | undefined | null): FlavorPack {
  return (id && FLAVOR_PACKS[id]) || neutral
}

/** 把 ${personaName} 占位符换成真实人格名；未提供时退到中性称呼 */
export function fillPersona(template: string, personaName?: string): string {
  return template.split(PERSONA_PLACEHOLDER).join(personaName?.trim() || '她')
}

export interface ResolvedFlavorPack extends Omit<FlavorPack, 'toolLabel' | 'pokeLines'> {
  toolLabel: (toolName: string) => string
  pokeLines: Record<PokeEmotion, string>
}

/** 一步到位拿到"可直接渲染"的文案（占位符已替换） */
export function renderFlavorPack(
  id: FlavorPackId | undefined | null,
  personaName?: string,
): ResolvedFlavorPack {
  const pack = getFlavorPack(id)
  const fill = (text: string) => fillPersona(text, personaName)
  return {
    ...pack,
    welcomeTitle: fill(pack.welcomeTitle),
    inspirationChips: pack.inspirationChips.map(fill) as unknown as readonly [string, string, string],
    composerPlaceholder: fill(pack.composerPlaceholder),
    ephemeralPlaceholder: fill(pack.ephemeralPlaceholder),
    thinkingLabel: fill(pack.thinkingLabel),
    toolLabel: (toolName: string) => fill(pack.toolLabel(toolName)),
    emptySearch: fill(pack.emptySearch),
    emptyBookshelf: fill(pack.emptyBookshelf),
    pokeLines: {
      excited: fill(pack.pokeLines.excited),
      happy: fill(pack.pokeLines.happy),
      lazy: fill(pack.pokeLines.lazy),
      plain: fill(pack.pokeLines.plain),
      low: fill(pack.pokeLines.low),
    },
  }
}
