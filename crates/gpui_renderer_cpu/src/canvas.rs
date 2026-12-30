use crate::DamageRegion;
use gpui::{DevicePixels, Size, size};

#[cfg(gpui_frame_damage)]
#[derive(Clone, Copy)]
enum LastFrame<'a> {
    Missing,
    Here,
    Elsewhere(&'a [u32]),
}

/// The memory a frame is drawn into.
///
/// Every pixel is one `0xAARRGGBB` value with premultiplied color, which is what X11 and Wayland
/// call `ARGB8888` on little-endian machines. An opaque window ignores the alpha channel.
pub struct Canvas<'a> {
    pixels: &'a mut [u32],
    width: usize,
    height: usize,
    /// The number of the first row, which isn't zero in a part of a canvas.
    top: usize,
    /// The columns and rows to draw.
    limit: DamageRegion,
    /// Where to find the pixels of the last frame when something scrolls.
    #[cfg(gpui_frame_damage)]
    last_frame: LastFrame<'a>,
}

/// All columns of `height` rows from `top` on.
fn limit(width: usize, top: usize, height: usize) -> DamageRegion {
    DamageRegion {
        left: 0,
        top: top as i32,
        right: width as i32,
        bottom: (top + height) as i32,
    }
}

impl<'a> Canvas<'a> {
    /// Wraps rows of `width` pixels without gaps between them, from top to bottom.
    ///
    /// Panics if `pixels` doesn't hold exactly `width * height` of them.
    pub fn new(pixels: &'a mut [u32], width: usize, height: usize) -> Self {
        assert_eq!(
            pixels.len(),
            width * height,
            "the canvas has the wrong number of pixels"
        );
        Self {
            pixels,
            width,
            height,
            top: 0,
            limit: limit(width, 0, height),
            #[cfg(gpui_frame_damage)]
            last_frame: LastFrame::Missing,
        }
    }

    /// Says that all pixels still are what the renderer drew last, so that it can move them when
    /// something scrolls.
    #[cfg_attr(not(gpui_frame_damage), expect(unused_mut))]
    pub fn with_last_frame(mut self) -> Self {
        #[cfg(gpui_frame_damage)]
        {
            self.last_frame = LastFrame::Here;
        }
        self
    }

    /// Lets the Wayland backend scroll from a busy buffer of the same dimensions.
    ///
    /// Draw with age 1, then copy any stale pixels outside the returned regions
    /// from the same buffer. Panics if the number of pixels differs.
    #[doc(hidden)]
    #[cfg_attr(not(gpui_frame_damage), expect(unused_mut))]
    pub fn with_last_frame_from(mut self, pixels: &'a [u32]) -> Self {
        assert_eq!(pixels.len(), self.pixels.len(), "wrong frame size");
        #[cfg(gpui_frame_damage)]
        {
            self.last_frame = LastFrame::Elsewhere(pixels);
        }
        self
    }

    #[cfg(gpui_frame_damage)]
    pub(crate) fn has_last_frame(&self) -> bool {
        !matches!(self.last_frame, LastFrame::Missing)
    }

    /// Moves pixels down by `by` rows, or up if that is negative, so that they fill `to`.
    #[cfg(gpui_frame_damage)]
    pub(crate) fn scroll(&mut self, to: DamageRegion, by: i32) {
        let columns = to.left as usize..to.right as usize;
        if let LastFrame::Elsewhere(source) = self.last_frame {
            for row in to.top..to.bottom {
                let src = (row - by) as usize * self.width + columns.start;
                let dst = row as usize * self.width + columns.start;
                self.pixels[dst..dst + columns.len()]
                    .copy_from_slice(&source[src..src + columns.len()]);
            }
            return;
        }
        let mut copy = |row: i32| {
            let from = (row - by) as usize * self.width;
            let to = row as usize * self.width + columns.start;
            self.pixels
                .copy_within(from + columns.start..from + columns.end, to);
        };
        if by < 0 {
            (to.top..to.bottom).for_each(&mut copy);
        } else {
            (to.top..to.bottom).rev().for_each(&mut copy);
        }
    }

    /// Cuts the canvas into bands of up to `rows` rows.
    pub(crate) fn split(self, rows: usize) -> impl Iterator<Item = Self> {
        let Self { pixels, width, .. } = self;
        pixels
            .chunks_mut(width.saturating_mul(rows).max(1))
            .enumerate()
            .map(move |(index, pixels)| {
                let (top, height) = (index * rows, pixels.len() / width);
                Self {
                    pixels,
                    width,
                    height,
                    top,
                    limit: limit(width, top, height),
                    #[cfg(gpui_frame_damage)]
                    last_frame: LastFrame::Missing,
                }
            })
    }

    /// The same canvas, of which only `part` is drawn.
    pub(crate) fn limited(&mut self, part: DamageRegion) -> Canvas<'_> {
        Canvas {
            pixels: self.pixels,
            limit: part,
            ..*self
        }
    }

    /// The part of `area` that is drawn into this canvas.
    pub(crate) fn cut(&self, area: DamageRegion) -> DamageRegion {
        area.intersect(self.limit)
    }

    /// The size in device pixels.
    pub fn size(&self) -> Size<DevicePixels> {
        size(
            DevicePixels(self.width as i32),
            DevicePixels(self.height as i32),
        )
    }

    /// The pixels of `area` as rows, each with its number.
    pub(crate) fn rows(&mut self, area: DamageRegion) -> impl Iterator<Item = (i32, &mut [u32])> {
        let columns = area.left as usize..area.right as usize;
        let rows = (area.bottom - area.top).max(0) as usize;
        self.pixels
            .chunks_exact_mut(self.width.max(1))
            .skip((area.top as usize).saturating_sub(self.top))
            .take(rows)
            .zip(area.top..)
            .map(move |(row, y)| (y, &mut row[columns.clone()]))
    }

    /// How many pixels a row is after the one above it.
    pub(crate) fn stride(&self) -> usize {
        self.width
    }

    /// All pixels from one on, to the right and in the rows below.
    pub(crate) fn pixels_from(&mut self, x: i32, y: i32) -> &mut [u32] {
        &mut self.pixels[(y as usize - self.top) * self.width + x as usize..]
    }
}
