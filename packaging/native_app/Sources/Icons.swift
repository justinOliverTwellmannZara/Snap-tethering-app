// Toolbar icons, drawn with paths (no image files), so they take the theme's
// colours and stay sharp at any type size. Designed on a 24 x 24 grid with y
// pointing down; drawn into flipped views.

import AppKit

enum Icon {
    case shoot, liveView, camera, focus, raw, copyRated, fullScreen, exitFullScreen, quit
    case pin, retry, newSession, stripRight, stripBottom, folder, gear, grid, af, afClick
    case star, starFilled, close, refresh, back, liveDot, overlay, battery, card, bracket, reference
    case timelapse, wireless
}

enum Icons {
    static func draw(_ icon: Icon, in r: NSRect, color: NSColor) {
        let side = min(r.width, r.height)
        let s = side / 24
        let ox = r.midX - side / 2, oy = r.midY - side / 2
        func p(_ x: CGFloat, _ y: CGFloat) -> NSPoint { return NSPoint(x: ox + x * s, y: oy + y * s) }
        func line(_ pts: [(CGFloat, CGFloat)], closed: Bool = false) -> NSBezierPath {
            let b = NSBezierPath()
            for (i, q) in pts.enumerated() {
                if i == 0 { b.move(to: p(q.0, q.1)) } else { b.line(to: p(q.0, q.1)) }
            }
            if closed { b.close() }
            return b
        }
        func circle(_ cx: CGFloat, _ cy: CGFloat, _ rad: CGFloat) -> NSBezierPath {
            return NSBezierPath(ovalIn: NSRect(x: ox + (cx - rad) * s, y: oy + (cy - rad) * s,
                                               width: 2 * rad * s, height: 2 * rad * s))
        }
        func rrect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ rad: CGFloat) -> NSBezierPath {
            return NSBezierPath(roundedRect: NSRect(x: ox + x * s, y: oy + y * s, width: w * s, height: h * s),
                                xRadius: rad * s, yRadius: rad * s)
        }
        // angles in degrees, y-down grid: use clockwise flag accordingly
        func arc(_ cx: CGFloat, _ cy: CGFloat, _ rad: CGFloat, _ a0: CGFloat, _ a1: CGFloat) -> NSBezierPath {
            let b = NSBezierPath()
            b.appendArc(withCenter: p(cx, cy), radius: rad * s, startAngle: a0, endAngle: a1, clockwise: false)
            return b
        }
        var strokes: [NSBezierPath] = []
        var fills: [NSBezierPath] = []

        switch icon {
        case .shoot:
            // camera body, prism hump, lens
            let body = NSBezierPath()
            body.move(to: p(3, 8.5))
            body.line(to: p(7.5, 8.5)); body.line(to: p(9.2, 5.5)); body.line(to: p(14.8, 5.5))
            body.line(to: p(16.5, 8.5)); body.line(to: p(21, 8.5)); body.line(to: p(21, 19))
            body.line(to: p(3, 19)); body.close()
            strokes.append(body)
            strokes.append(circle(12, 13.5, 3.8))
            fills.append(circle(18.2, 11, 0.9))
        case .liveView:
            // an eye: what the camera sees, live
            let e = NSBezierPath()
            e.move(to: p(2, 12))
            e.curve(to: p(22, 12), controlPoint1: p(7, 4.5), controlPoint2: p(17, 4.5))
            e.curve(to: p(2, 12), controlPoint1: p(17, 19.5), controlPoint2: p(7, 19.5))
            e.close()
            strokes.append(e)
            strokes.append(circle(12, 12, 3.6))
            fills.append(circle(12, 12, 1.5))
        case .liveDot:
            fills.append(circle(12, 12, 5))
        case .camera:
            // three sliders: the camera's settings
            for (y, k) in [(6, 15), (12, 8), (18, 13)] as [(CGFloat, CGFloat)] {
                strokes.append(line([(3, y), (21, y)]))
                fills.append(circle(k, y, 2.3))
            }
        case .focus:
            // AF brackets + centre point
            strokes.append(line([(3, 8), (3, 3), (8, 3)]))
            strokes.append(line([(16, 3), (21, 3), (21, 8)]))
            strokes.append(line([(21, 16), (21, 21), (16, 21)]))
            strokes.append(line([(8, 21), (3, 21), (3, 16)]))
            strokes.append(rrect(8.5, 8.5, 7, 7, 1))
            fills.append(circle(12, 12, 1.2))
        case .raw:
            // the sensor's colour grid
            strokes.append(rrect(3.5, 3.5, 17, 17, 2))
            for i in 0..<3 {
                for j in 0..<3 where (i + j) % 2 == 0 {
                    fills.append(rrect(5.5 + CGFloat(i) * 4.67, 5.5 + CGFloat(j) * 4.67, 3.6, 3.6, 0.6))
                }
            }
        case .copyRated:
            fills.append(starPath(center: p(9, 9), outer: 6.5 * s, inner: 2.7 * s))
            strokes.append(line([(17, 9), (17, 20)]))
            strokes.append(line([(13.5, 16.5), (17, 20), (20.5, 16.5)]))
            strokes.append(line([(4, 21), (12, 21)]))
        case .fullScreen:
            strokes.append(line([(3, 9), (3, 3), (9, 3)]))
            strokes.append(line([(15, 3), (21, 3), (21, 9)]))
            strokes.append(line([(21, 15), (21, 21), (15, 21)]))
            strokes.append(line([(9, 21), (3, 21), (3, 15)]))
        case .exitFullScreen:
            strokes.append(line([(3, 9), (9, 9), (9, 3)]))
            strokes.append(line([(15, 3), (15, 9), (21, 9)]))
            strokes.append(line([(21, 15), (15, 15), (15, 21)]))
            strokes.append(line([(9, 21), (9, 15), (3, 15)]))
        case .quit:
            // power symbol
            let a = NSBezierPath()
            a.appendArc(withCenter: p(12, 13), radius: 8 * s, startAngle: -60, endAngle: 240, clockwise: false)
            strokes.append(a)
            strokes.append(line([(12, 3), (12, 12)]))
        case .pin:
            strokes.append(line([(9, 3), (15, 3)]))
            strokes.append(line([(10, 3), (10, 10), (7, 14), (17, 14), (14, 10), (14, 3)]))
            strokes.append(line([(12, 14), (12, 21)]))
        case .retry, .refresh:
            let a = NSBezierPath()
            a.appendArc(withCenter: p(12, 12), radius: 8 * s, startAngle: 20, endAngle: 300, clockwise: false)
            strokes.append(a)
            strokes.append(line([(15.5, 2.8), (17, 6.2), (13.4, 7.5)]))
        case .newSession:
            strokes.append(line([(3, 6), (9, 6), (11, 8), (21, 8), (21, 19), (3, 19)], closed: true))
            strokes.append(line([(12, 10.5), (12, 16.5)]))
            strokes.append(line([(9, 13.5), (15, 13.5)]))
        case .folder:
            strokes.append(line([(3, 6), (9, 6), (11, 8), (21, 8), (21, 19), (3, 19)], closed: true))
        case .stripRight:
            strokes.append(rrect(3, 4, 18, 16, 2))
            fills.append(rrect(14.5, 5.5, 5, 13, 1))
        case .stripBottom:
            strokes.append(rrect(3, 4, 18, 16, 2))
            fills.append(rrect(4.5, 14, 15, 4.5, 1))
        case .gear:
            for k in 0..<8 {
                let ang = CGFloat(k) * CGFloat.pi / 4
                let x0 = 12 + 6.5 * cos(ang), y0 = 12 + 6.5 * sin(ang)
                let x1 = 12 + 9.5 * cos(ang), y1 = 12 + 9.5 * sin(ang)
                strokes.append(line([(x0, y0), (x1, y1)]))
            }
            strokes.append(circle(12, 12, 6.5))
            strokes.append(circle(12, 12, 2.6))
        case .grid:
            strokes.append(rrect(3, 4, 18, 16, 1.5))
            strokes.append(line([(9, 4), (9, 20)]))
            strokes.append(line([(15, 4), (15, 20)]))
            strokes.append(line([(3, 9.33), (21, 9.33)]))
            strokes.append(line([(3, 14.67), (21, 14.67)]))
        case .af:
            strokes.append(circle(12, 12, 7))
            strokes.append(line([(12, 2), (12, 7)]))
            strokes.append(line([(12, 17), (12, 22)]))
            strokes.append(line([(2, 12), (7, 12)]))
            strokes.append(line([(17, 12), (22, 12)]))
        case .afClick:
            strokes.append(rrect(3, 3, 11, 11, 1))
            strokes.append(line([(12, 12), (20, 15), (16.5, 16.5), (15, 20)], closed: true))
        case .star:
            strokes.append(starPath(center: p(12, 12.6), outer: 9.5 * s, inner: 3.9 * s))
        case .starFilled:
            fills.append(starPath(center: p(12, 12.6), outer: 9.5 * s, inner: 3.9 * s))
        case .close:
            strokes.append(line([(6, 6), (18, 18)]))
            strokes.append(line([(18, 6), (6, 18)]))
        case .overlay:
            // a frame laid over a picture
            strokes.append(rrect(3, 6, 14, 12, 1.5))
            strokes.append(rrect(7, 3, 14, 12, 1.5))
            strokes.append(line([(5, 16), (9, 12), (12, 15), (14, 13), (16.5, 16)]))
        case .battery:
            strokes.append(rrect(2.5, 7, 17, 10, 2))
            fills.append(rrect(20, 10, 2, 4, 0.8))
        case .card:
            // memory card with a clipped corner
            strokes.append(line([(6, 3), (18, 3), (18, 21), (6, 21), (6, 7)], closed: true))
            for x in [9.5, 12.5, 15.5] as [CGFloat] { strokes.append(line([(x, 4.5), (x, 8)])) }
        case .bracket:
            // three frames, dark -> bright
            strokes.append(rrect(2, 8, 6, 8, 1))
            fills.append(rrect(9, 6, 6, 12, 1))
            strokes.append(rrect(16, 8, 6, 8, 1))
            strokes.append(line([(4, 21), (20, 21)]))
        case .reference:
            // two panes, the left one pinned
            strokes.append(rrect(2.5, 5, 19, 14, 1.5))
            strokes.append(line([(12, 5), (12, 19)]))
            fills.append(rrect(4, 6.5, 6.5, 11, 0.8))
        case .back:
            strokes.append(line([(14, 5), (7, 12), (14, 19)]))
        case .wireless:
            // a dot with three Wi-Fi arcs
            fills.append(rrect(10.5, 17, 3, 3, 1.5))
            strokes.append(arc(12, 18.5, 5, 225, 315))
            strokes.append(arc(12, 18.5, 9, 225, 315))
            strokes.append(arc(12, 18.5, 13, 228, 312))
        case .timelapse:
            // a stopwatch: dial, button on top, hands
            strokes.append(circle(12, 13.5, 8))
            fills.append(rrect(10, 2, 4, 2.5, 0.6))
            strokes.append(line([(12, 4.5), (12, 5.5)]))
            strokes.append(line([(12, 13.5), (12, 8.5)]))
            strokes.append(line([(12, 13.5), (15.5, 15.5)]))
            strokes.append(line([(18.5, 6), (19.8, 7.3)]))
        }

        color.setStroke()
        color.setFill()
        for b in strokes {
            b.lineWidth = max(1, 1.6 * s)
            b.lineCapStyle = .roundLineCapStyle
            b.lineJoinStyle = .roundLineJoinStyle
            b.stroke()
        }
        for b in fills { b.fill() }
    }

    /// Five-pointed star, point up, in a flipped view.
    static func starPath(center c: NSPoint, outer: CGFloat, inner: CGFloat) -> NSBezierPath {
        let b = NSBezierPath()
        for k in 0..<10 {
            let rad = k % 2 == 0 ? outer : inner
            let ang = -CGFloat.pi / 2 + CGFloat(k) * CGFloat.pi / 5
            let q = NSPoint(x: c.x + rad * cos(ang), y: c.y + rad * sin(ang))
            if k == 0 { b.move(to: q) } else { b.line(to: q) }
        }
        b.close()
        b.lineJoinStyle = .roundLineJoinStyle
        return b
    }
}
