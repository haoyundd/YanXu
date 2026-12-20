import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 前端开发期间将真实 API 与事件流转发到本机后端。
export default defineConfig({plugins:[react()],server:{port:5173,proxy:{'/api':{target:'http://127.0.0.1:8766',changeOrigin:true}}}});
