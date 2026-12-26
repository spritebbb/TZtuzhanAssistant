/** NP-11：迷你速聊窗入口（minichat.html）。独立小窗，直连后端流式接口。
 *
 *  样式：minichat.html 不加载 style.css（那是主窗的全局表，会把整套应用规则带进这扇小窗），
 *  所以三层设计系统必须在入口显式引入，顺序与 style.css 一致：原子层 → 语义层 → 本窗组件层。
 *  MiniChat.vue 自身零 <style>，全部 .mini* 规则在 styles/mini-chat.css（零裸色值）。
 */
import { createApp } from 'vue'

import './styles/primitives.css'
import './styles/themes.css'
import './styles/mini-chat.css'
import MiniChat from './components/MiniChat.vue'

createApp(MiniChat).mount('#minichat')
