/** @type {import('tailwindcss').Config} */
const themedColors = (family) =>
  Object.fromEntries(
    [50, 100, 200, 300, 400, 500, 600, 700, 800, 900].map((shade) => [
      shade,
      `rgb(var(--${family}-${shade}) / <alpha-value>)`,
    ])
  )

export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        accent: themedColors('accent'),
        neutral: themedColors('neutral'),
        primary: themedColors('accent'),
        // Backward-compatibility aliases mapped cleanly to unified design tokens
        xm: themedColors('accent'),
        xmgray: themedColors('neutral'),
        white: 'rgb(var(--surface-rgb) / <alpha-value>)',
      },
      fontFamily: {
        sans: ['var(--sans)'],
        mono: ['var(--mono)'],
        display: ['var(--display)'],
      },
      spacing: {
        '18': '4.5rem',
        '22': '5.5rem',
        '30': '7.5rem',
      },
      borderRadius: {
        xl: '0.875rem',
        '2xl': '1.125rem',
        '3xl': '1.5rem',
      },
      boxShadow: {
        subtle: 'var(--shadow-xs)',
        card: 'var(--shadow-sm)',
        popover: 'var(--shadow-md)',
        dialog: 'var(--shadow-lg)',
        xm: 'var(--shadow-xs)',
        'xm-md': 'var(--shadow-sm)',
        'xm-lg': 'var(--shadow-md)',
        'xm-hover': 'var(--shadow-md)',
        'xm-card': 'var(--shadow-xs)',
      },
      transitionDuration: {
        '200': '200ms',
        '250': '250ms',
      },
      animation: {
        'fade-up': 'fadeUp 0.35s cubic-bezier(0.16, 1, 0.3, 1)',
        'fade-in': 'fadeIn 0.2s ease-out',
        'pulse-slow': 'pulse 3s ease-in-out infinite',
      },
      keyframes: {
        fadeUp: {
          '0%': { opacity: '0', transform: 'translateY(10px)' },
          '100%': { opacity: '1', transform: 'translateY(0)' },
        },
        fadeIn: {
          '0%': { opacity: '0' },
          '100%': { opacity: '1' },
        },
      },
    },
  },
  plugins: [],
}
