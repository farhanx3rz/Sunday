import * as React from 'react'
import { cn } from '../../lib/utils'

export const FieldGroup: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => <div className={cn('flex flex-col gap-4', className)} {...props} />

export const Field: React.FC<React.HTMLAttributes<HTMLDivElement>> = ({
  className,
  ...props
}) => (
  <div
    className={cn(
      'flex flex-col gap-1.5 data-[disabled=true]:opacity-50',
      className,
    )}
    {...props}
  />
)

export const FieldLabel = React.forwardRef<
  HTMLLabelElement,
  React.LabelHTMLAttributes<HTMLLabelElement>
>(({ className, ...props }, ref) => (
  <label
    ref={ref}
    className={cn('text-[13px] font-medium text-foreground leading-none', className)}
    {...props}
  />
))
FieldLabel.displayName = 'FieldLabel'

export const FieldDescription: React.FC<React.HTMLAttributes<HTMLParagraphElement>> = ({
  className,
  ...props
}) => (
  <p className={cn('text-[12px] text-muted-foreground leading-snug', className)} {...props} />
)

export const FieldError: React.FC<React.HTMLAttributes<HTMLParagraphElement>> = ({
  className,
  ...props
}) => (
  <p
    role="alert"
    className={cn('text-[12px] text-[#f28b8f] leading-snug', className)}
    {...props}
  />
)

export const FieldSet: React.FC<React.FieldsetHTMLAttributes<HTMLFieldSetElement>> = ({
  className,
  ...props
}) => <fieldset className={cn('flex flex-col gap-3 border-0 p-0 m-0', className)} {...props} />

export const FieldLegend: React.FC<React.HTMLAttributes<HTMLLegendElement>> = ({
  className,
  ...props
}) => (
  <legend className={cn('text-[13px] font-medium text-foreground mb-1', className)} {...props} />
)
