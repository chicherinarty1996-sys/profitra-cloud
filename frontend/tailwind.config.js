/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        base: '#080b12',
        panel: '#101622',
        panel2: '#151d2c',
        line: '#253047',
        accent: '#38d9a9',
        danger: '#ff6b6b',
        warn: '#fcc419',
        muted: '#8b9bb4',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'ui-monospace', 'monospace'],
      },
    },
  },
  plugins: [],
}
