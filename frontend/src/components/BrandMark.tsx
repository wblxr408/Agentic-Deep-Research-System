export default function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <span className="brand-mark" aria-hidden="true" style={{ width: size, height: size }}>
      <svg viewBox="0 0 28 28" width={size} height={size} fill="none">
        <rect x="1" y="1" width="26" height="26" rx="7" className="brand-mark-bg" />
        <path
          d="M8.5 19.2L12.7 9.4H15.3L19.5 19.2"
          className="brand-mark-stroke"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <path
          d="M10.4 15.6H17.6"
          className="brand-mark-accent"
          strokeWidth="1.9"
          strokeLinecap="round"
        />
        <circle cx="14" cy="8.2" r="1.6" className="brand-mark-dot" />
      </svg>
    </span>
  )
}
