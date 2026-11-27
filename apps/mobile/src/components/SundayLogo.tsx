import React from 'react'

export const SundayLogo: React.FC<{ size?: number; className?: string }> = ({ size = 28, className = '' }) => (
  <img
    src="/logo.png"
    alt=""
    width={size}
    height={size}
    aria-hidden="true"
    style={{ width: size, height: size }}
    className={`rounded-xl shrink-0 object-cover shadow-sm ${className}`.trim()}
  />
)
