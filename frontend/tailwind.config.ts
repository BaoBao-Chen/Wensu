import type { Config } from 'tailwindcss'

// 语义令牌 → CSS 变量映射；色值本身只在 src/styles/tokens.css 中定义
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        jade: {
          DEFAULT: 'var(--jade)',
          d: 'var(--jade-d)',
          dd: 'var(--jade-dd)',
          l: 'var(--jade-l)',
          soft: 'var(--jade-soft)',
          '05': 'var(--jade-05)',
          '10': 'var(--jade-10)',
        },
        orange: {
          DEFAULT: 'var(--orange)',
          d: 'var(--orange-d)',
          '05': 'var(--orange-05)',
          '10': 'var(--orange-10)',
        },
        paper: { DEFAULT: 'var(--paper)', 2: 'var(--paper-2)', 3: 'var(--paper-3)' },
        ink: { DEFAULT: 'var(--ink)', 2: 'var(--ink-2)', 3: 'var(--ink-3)', 4: 'var(--ink-4)' },
        line: { DEFAULT: 'var(--line)', 2: 'var(--line-2)', soft: 'var(--line-soft)' },
        gold: 'var(--gold)',
        red: 'var(--red)',
      },
      fontFamily: {
        serif: ['var(--serif)'],
        sans: ['var(--sans)'],
        mono: ['var(--mono)'],
      },
      boxShadow: {
        'sh-1': 'var(--sh-1)',
        'sh-2': 'var(--sh-2)',
        'sh-3': 'var(--sh-3)',
      },
    },
  },
  plugins: [],
} satisfies Config
