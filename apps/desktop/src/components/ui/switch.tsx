import * as React from 'react'
import { Switch as BaseSwitch } from '@base-ui/react/switch'
import { cn } from '../../lib/utils'

export interface SwitchProps extends React.ComponentPropsWithoutRef<typeof BaseSwitch.Root> {
  tone?: 'accent' | 'positive' | 'online' | 'amber' | 'sky'
}

export const Switch = React.forwardRef<HTMLButtonElement, SwitchProps>(
  ({ className, tone = 'accent', ...props }, ref) => {
    const checkedColor =
      tone === 'positive'
        ? 'data-[checked]:bg-positive data-[checked]:border-positive'
        : tone === 'online' || tone === 'sky'
          ? 'data-[checked]:bg-online data-[checked]:border-online'
          : 'data-[checked]:bg-accent data-[checked]:border-accent'

    return (
      <BaseSwitch.Root
        ref={ref}
        className={cn(
          'relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-white/[0.16] bg-secondary transition-[background-color,border-color] duration-150 ease-sunday focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-45',
          checkedColor,
          className,
        )}
        {...props}
      >
        <BaseSwitch.Thumb className="pointer-events-none block size-3.5 translate-x-0.5 rounded-full bg-foreground transition-transform duration-150 ease-sunday data-[checked]:translate-x-[17px] data-[checked]:bg-[#0f0f10]" />
      </BaseSwitch.Root>
    )
  },
)
Switch.displayName = 'Switch'
