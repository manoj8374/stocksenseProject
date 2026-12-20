import { API_BASE, type NewsImage } from "@/lib/api";

// Charts and tables read from news articles. Each thumbnail opens the full image;
// the caption links to the article it came from.
const NewsImages = ({ images, heading }: { images?: NewsImage[]; heading: string }) =>
  images && images.length ? (
    <div className="mt-4">
      <p className="text-xs font-medium text-muted-foreground mb-2">{heading}</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {images.map((image, i) => {
          const label = image.title || image.article_title;
          return (
            <figure key={i} className="rounded-md border bg-card overflow-hidden">
              <a href={`${API_BASE}${image.full}`} target="_blank" rel="noopener noreferrer" title="Open full image">
                <img
                  src={`${API_BASE}${image.thumb}`}
                  alt={image.description || label}
                  loading="lazy"
                  className="w-full max-h-64 object-contain bg-white"
                  onError={(e) => {
                    const figure = e.currentTarget.closest("figure");
                    if (figure) figure.style.display = "none";
                  }}
                />
              </a>
              <figcaption className="p-2 text-xs">
                <span className="capitalize font-medium">{image.kind}</span>
                {label ? `: ${label}` : ""}
                {image.link && (
                  <a
                    href={image.link}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="block text-muted-foreground hover:underline truncate"
                  >
                    {image.source ? `From ${image.source}` : "Open article"}
                  </a>
                )}
              </figcaption>
            </figure>
          );
        })}
      </div>
    </div>
  ) : null;

export default NewsImages;
