/** @type {import('tailwindcss').Config} */
export default {
  darkMode: ['class'],
  content: [
    './index.html',
    './src/**/*.{js,ts,jsx,tsx}',
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Geist Variable"', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        display: ['"Geist Variable"', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        mono: ['"Geist Mono Variable"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
        handwriting: ['"Patrick Hand"', '"Caveat"', 'cursive'],
      },
      colors: {
        border: 'hsl(var(--border))',
        input: 'hsl(var(--input))',
        ring: 'hsl(var(--ring))',
        background: 'hsl(var(--background))',
        foreground: 'hsl(var(--foreground))',
        primary: {
          DEFAULT: 'hsl(var(--primary))',
          foreground: 'hsl(var(--primary-foreground))',
        },
        secondary: {
          DEFAULT: 'hsl(var(--secondary))',
          foreground: 'hsl(var(--secondary-foreground))',
        },
        destructive: {
          DEFAULT: 'hsl(var(--destructive))',
          foreground: 'hsl(var(--destructive-foreground))',
        },
        muted: {
          DEFAULT: 'hsl(var(--muted))',
          foreground: 'hsl(var(--muted-foreground))',
        },
        accent: {
          DEFAULT: 'hsl(var(--accent))',
          foreground: 'hsl(var(--accent-foreground))',
        },
        popover: {
          DEFAULT: 'hsl(var(--popover))',
          foreground: 'hsl(var(--popover-foreground))',
        },
        card: {
          DEFAULT: 'hsl(var(--card))',
          foreground: 'hsl(var(--card-foreground))',
        },
        positive: 'hsl(var(--positive))',
        online: 'hsl(var(--online))',
        sidebar: {
          DEFAULT: 'hsl(var(--sidebar))',
          foreground: 'hsl(var(--sidebar-foreground))',
          border: 'hsl(var(--sidebar-border))',
        },
        sunday: {
          black: '#0f0f10',
          navy: '#141415',
          panel: '#19191b',
          raised: '#232325',
          border: 'rgba(237, 237, 237, 0.08)',
          cyan: '#f5a623',
          muted: '#85858b',
        },
        gold: {
          100: '#fef3d6',
          200: '#fde29f',
          300: '#f8c35c',
          400: '#f5a623',
          500: '#d9860d',
          600: '#b36b06',
        },
        chart: {
          background: 'var(--chart-background)',
          foreground: 'var(--chart-foreground)',
          'foreground-muted': 'var(--chart-foreground-muted)',
          label: 'var(--chart-label)',
          'line-primary': 'var(--chart-line-primary)',
          'line-secondary': 'var(--chart-line-secondary)',
          crosshair: 'var(--chart-crosshair)',
          grid: 'var(--chart-grid)',
          'indicator-color': 'var(--chart-indicator-color)',
          'indicator-secondary-color': 'var(--chart-indicator-secondary-color)',
          'tooltip-background': 'var(--chart-tooltip-background)',
          'tooltip-foreground': 'var(--chart-tooltip-foreground)',
        },
      },
      borderRadius: {
        lg: 'var(--radius)',
        md: 'calc(var(--radius) - 2px)',
        sm: 'calc(var(--radius) - 4px)',
      },
      transitionTimingFunction: {
        sunday: 'cubic-bezier(0.22, 1, 0.36, 1)',
      },
      animation: {
        'fade-in': 'fadeIn 180ms cubic-bezier(0.22, 1, 0.36, 1)',
        'slide-up': 'slideUp 220ms cubic-bezier(0.22, 1, 0.36, 1)',
      },
      keyframes: {
        fadeIn: {
          from: { opacity: '0' },
          to: { opacity: '1' },
        },
        slideUp: {
          from: { opacity: '0', transform: 'translateY(8px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
      },
    },
  },
  plugins: [],
}
