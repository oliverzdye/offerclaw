import clsx from 'clsx'

interface BrandMarkProps {
  size?: number
  className?: string
  roundedClassName?: string
  imgClassName?: string
}

export default function BrandMark({
  size = 40,
  className,
  roundedClassName = 'rounded-xl',
  imgClassName,
}: BrandMarkProps) {
  return (
    <div
      className={clsx(
        'flex items-center justify-center bg-[var(--accent-primary)] shadow-[0_8px_24px_rgba(0,229,204,0.18)]',
        roundedClassName,
        className
      )}
      style={{ width: size, height: size }}
    >
      <img
        src={import.meta.env.BASE_URL + 'autofinder-logo.svg'}
        alt="AutoFinder"
        className={clsx('block object-contain', imgClassName)}
        style={{ width: size * 0.62, height: size * 0.62 }}
      />
    </div>
  )
}
