/**
 * The images a tool call answered with (docs/specs/code-sessions.md §18): what the agent
 * looked at, small in the timeline, large on a tap. They come from this app's own server
 * (which has them from the job's log on its computer), never from an address in the job.
 */
import { useContext, useState } from 'react'
import { ZoomableImage } from '@/components/ui/ZoomableImage'
import { t } from '@/lib/i18n'
import { viewedImageProblem, viewedImageUrl } from './api'
import { JobContext } from './jobContext'
import type { ViewedImage } from './timelineTypes'

function Picture({ jobId, image, alt }: { jobId: string; image: ViewedImage; alt: string }) {
  // Why it couldn't load, which an <img> doesn't say ('' until that is known).
  const [problem, setProblem] = useState<string | null>(null)
  if (problem !== null) {
    return (
      <p className="py-1 text-xs text-muted">
        {t('This image can’t be shown.')} {problem}{' '}
        <button type="button" className="font-medium text-accent hover:underline" onClick={() => setProblem(null)}>{t('Retry')}</button>
      </p>
    )
  }
  return (
    // A fixed height: nothing in the thread moves when it arrives.
    <ZoomableImage src={viewedImageUrl(jobId, image)} alt={alt} title={alt} lazy
      onError={() => {
        setProblem('')
        void viewedImageProblem(jobId, image).then((why) => setProblem((now) => (now === null ? now : why)))
      }}
      className="h-36 min-w-16 max-w-full rounded-lg border border-border bg-surface-2 object-contain" />
  )
}

export function ViewedImages({ images, name }: { images: readonly ViewedImage[]; name?: string }) {
  const view = useContext(JobContext)
  if (!view || !images.length) return null
  return (
    <div data-testid="viewed-images" className="ml-7 flex flex-wrap gap-2 py-1">
      {images.map((image, i) => (
        <Picture key={`${image.seq}:${image.position}`} jobId={view.job.id} image={image}
          alt={name && images.length === 1 ? name : t('Image {n}', { n: i + 1 })} />
      ))}
    </div>
  )
}
