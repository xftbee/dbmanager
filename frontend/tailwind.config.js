/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{vue,js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        primary: {
          DEFAULT: '#1E90FF',
          dark: '#0066CC',
          darker: '#0052CC',
          light: '#4FAAFF',
        },
        bg: {
          primary: '#1A1A2E',
          secondary: '#16213E',
          card: '#0F3460',
          hover: 'rgba(30, 144, 255, 0.06)',
          overlay: 'rgba(0, 0, 0, 0.65)',
        },
        text: {
          primary: '#EAEAEA',
          secondary: '#A0A0A0',
          muted: '#606060',
          white: '#FFFFFF',
        },
        success: { DEFAULT: '#00D9A5', light: '#00D9A520' },
        warning: { DEFAULT: '#FFB800', light: '#FFB80020' },
        error:   { DEFAULT: '#FF4757', light: '#FF475720' },
        border: {
          DEFAULT: 'rgba(255,255,255,0.08)',
          light: 'rgba(255,255,255,0.15)',
        },
        mysql:      { DEFAULT: '#F97316' },
        postgresql: { DEFAULT: '#3B82F6' },
        mongodb:    { DEFAULT: '#22C55E' },
        redis:      { DEFAULT: '#EF4444' },
      },
      fontFamily: {
        sans: ['PingFang SC', 'Microsoft YaHei', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'Fira Code', 'Consolas', 'Monaco', 'monospace'],
      },
      boxShadow: {
        'glow-primary': '0 0 20px rgba(30, 144, 255, 0.3)',
        'glow-success': '0 0 20px rgba(0, 217, 165, 0.3)',
        'glow-error':   '0 0 20px rgba(255, 71, 87, 0.3)',
        'card': '0 4px 24px rgba(0, 0, 0, 0.4)',
        'modal': '0 20px 60px rgba(0, 0, 0, 0.6)',
      },
      backdropBlur: {
        'xs': '4px',
      },
      animation: {
        'fade-in':    'fadeIn 0.2s ease-out',
        'slide-up':   'slideUp 0.25s ease-out',
        'slide-right':'slideRight 0.2s ease-out',
        'scale-in':   'scaleIn 0.2s cubic-bezier(0.34, 1.56, 0.64, 1)',
        'spin-slow':  'spin 2s linear infinite',
        'pulse-slow': 'pulse 3s ease-in-out infinite',
        'shimmer':    'shimmer 1.5s infinite',
      },
      keyframes: {
        fadeIn: {
          '0%':   { opacity: '0' },
          '100%': { opacity: '1' },
        },
        slideUp: {
          '0%':   { opacity: '0', transform: 'translateY(12px)' },
          '100%': { opacity: '1', transform: 'translateY(0)' },
        },
        slideRight: {
          '0%':   { opacity: '0', transform: 'translateX(-8px)' },
          '100%': { opacity: '1', transform: 'translateX(0)' },
        },
        scaleIn: {
          '0%':   { opacity: '0', transform: 'scale(0.92)' },
          '100%': { opacity: '1', transform: 'scale(1)' },
        },
        shimmer: {
          '0%':   { backgroundPosition: '-200% 0' },
          '100%': { backgroundPosition: '200% 0' },
        },
      },
    },
  },
  plugins: [],
}
