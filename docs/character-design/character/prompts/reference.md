# 小青生成提示词

这里收录小青各类图片交给 GPT Image 的提示词：项目首页立绘、设定图册各页，以及小青观测站网页里的场景图、头像和互动四格图。形象设定见[角色设定集](../README.md)。

## 项目首页立绘

[小青全身立绘](../../../assets/xiaoqing-full-body.png)用于项目首页，竖版、透明背景。图像输入是小青的头像《小青.png》，也就是提示词里的 `Input image 1`。

```text
Use case: stylized-concept.
Asset type: a polished full-body character illustration for the GitHub README of XiaoQingBot.
Input image 1 is the identity and visual-style reference for XiaoQing. Preserve her recognizable facial design, muted gray-lavender short bob with small low side ponytail, wispy asymmetrical bangs, one curved ahoge, clear blue eyes, gold dangling five-point star earring, cream-white collared blouse, cocoa-brown ribbon bow, and muted navy-blue cardigan.
Subject: XiaoQing, a 20-year-old female university sophomore studying astronomy. She is lively, clever, warm, a little cheeky, and approachable. Draw her with attractive natural young-adult anime proportions, approximately 6.5 heads tall, a bright open smile and direct friendly eye contact.
Clothing: the same relaxed blue knitted cardigan and white collared blouse from the reference, a neat brown ribbon bow, a charcoal-blue knee-length pleated skirt, short ivory socks and simple brown flat loafers. Tasteful everyday university campus clothing with softly rendered fabric folds.
Pose and props: one single full-body standing character, gently turned three-quarter toward the viewer, relaxed weight on one leg, one hand lifted in a small friendly open-palm greeting, five naturally articulated fingers; the other arm comfortably holds a slim dark-blue astronomy observation notebook against her waist, its cover bearing one small gold ringed-planet emblem.
Style: charming polished Japanese anime character key visual, clean fine warm-dark linework, soft cel shading, restrained gentle gradients, subtle matte texture, expressive eyes, clear readable silhouette. Preserve the supplied portrait's soft friendly drawing language.
Palette: desaturated navy, gray-lavender, ivory, cocoa brown, small warm gold accents.
Composition: vertical portrait canvas, centered character, complete head-to-toe view including both shoes and the entire ahoge, generous clear margin above the hair and below the soles, all limbs comfortably inside the frame. Face and star earring remain readable when displayed at 320 pixels wide.
Background: genuine transparent alpha around the character. The artwork consists of the single character and her notebook. The canvas is clean and text-free.
Deliver a finished, high-quality original character illustration suitable for both light and dark GitHub README backgrounds.
```

## 设定图册

图页保留生成时的原尺寸，存为高质量 WebP。两版主立绘参考首页立绘和《小青.png》，其余图页参考对应版本的主立绘和《小青.png》。

### 共用人物规格

```text
The supplied images are the user's own original character XiaoQing. First reference is the authority for full outfit, silhouette, and body language. Second is the highest-priority authority for face, color, hair topology and rendering. Preserve her identity very closely. Muted smoky gray lavender chin-length bob (#898193), full round volume, irregular parted segmented bangs, a small exposed triangular forehead area, one delicate low arc ahoge pointing toward her own right, soft flipped ends. One small low side-tied tuft with a simple dark brown tie directly behind HER RIGHT ear, not woven, ends kick out softly; it appears to viewer's left in front or this exact 3/4 view. One longer curved cheek lock on that same side reaches the collar. Broad soft round cheeks, modest short rounded chin, small dot nose, high rounded thick black upper lash arcs, wide oval slate-to-light blue eyes with dark upper irises and pale pools at bottom, ordinary round catchlights. Warm light peach skin, very subtle peach cheek hatch, lively friendly open-mouth smile. Small 5-point matte antique gold star drop on a round stud, matching pair as established in project, only show nearer right ear in original 3/4 view. Cream pointed collar shirt with small cream buttons, broad muted cocoa-brown fabric bow with two long tails extending down the sternum, dusty blue loose hip-length V-neck knitted open cardigan with softly dropped shoulders, four matte brown buttons on her left (viewer's right in front), two low square patch pockets, ribbed placket, cuffs and hem, dark smoky navy-gray knee-length pleated skirt, off-white soft ankle socks, flat warm brown penny loafers. Navy hardcover notebook, fine gilt line border, single centered gold ringed Saturn and tiny dots, cream page edges, narrow muted ochre cloth bookmark. Original quiet warm paper-print anime style, delicate dark brown ink lines, subtle almost flat cel shadows with light paper-grain, muted midtones and approachable expression. She is a 20-year-old second-year astronomy student, lively and wry. No glamour makeup, no long hair, no giant towering hair antenna, no pointy chin, no gloss or saturated violet.
```

### 两版比例

#### 非 Q 版

```text
Natural anime illustration proportions about 6 heads tall, matching the original full-body reference. Preserve the reference's large eyes, rounded cheek plane and short jaw, hips and legs as in reference, comfortable clothing volume.
```

#### Q 版

```text
Chibi adaptation of the identical 20-year-old character, between about 2.7 and 2.9 heads tall measured without ahoge. Large rounded head, compact torso and short rounded limbs with simple but readable hands. Preserve eye and bang architecture, shape of cheeks, right low tuft and recognizable costume, all four buttons, bow tails and notebook. Fine soft contour with slight extra silhouette clarity for desktop scale.
```

### 各页任务

每次将共用人物规格、对应的比例和该页任务拼接。01 非 Q 版用竖幅，Q 版用方幅。02–07 将对应主立绘放在第一张参考图，《小青.png》放在第二张。

#### 01 主立绘

```text
Create a single full-body key visual, warm nearly-white paper background, isolated with at most a tiny faint contact shadow. Follow the full-body reference's welcoming three-quarter silhouette closely, her face tilted slightly toward the viewer's right with her right ear and little side tuft clear on viewer's left. Left hand waves lightly at shoulder/head height on viewer's right, right arm holds the Saturn notebook against her ribs at viewer's left, book cover facing out. Relaxed weight shift, slight asymmetry through the shoulders and feet, truly friendly wide open smile with bright attentive eyes. Frame precisely the whole ahoge and both loafers with comfortable whitespace. Keep hand anatomy readable and drawing style exceptionally close to the supplied references. Single character only, no text, no other panels, no motifs behind her.
```

#### 02-turnaround

```text
A wide professional animation turnaround. Exactly four independent evenly spaced drawings in one row in this exact order: straight FRONT, her true RIGHT PROFILE facing toward image right (right ear and low tuft visible), straight BACK (tuft on viewer's right), three-quarter with nose pointing toward image right (tuft on viewer's left). Use absolutely consistent crown height, rests, shoulder width where possible, hip/skirt/hem and feet heights, same subject scale and equal margins. Flat orthographic camera at mid-body height, no foreshortening. Soft closed smile, both hands empty, arms relaxed slightly apart, simple neutral stance. Front: four brown cardigan buttons on viewer's right, two patch pockets, same roomy cropped-at-hips silhouette as master. Back: plain knit fabric and flat ribbed hem, same crown and neckline, head turned exactly away, no cheeks visible. True side view shows just one eye and one arm as appropriate. Small clear uppercase labels above: FRONT, RIGHT, BACK, THREE QUARTER. Very pale hairline horizontal guides, warm ivory flat backdrop. Prioritize orientation and character fidelity. Use 3:2/16:9 landscape, maximize figure height with modest margins.
```

#### 03-expressions

```text
A landscape 3x3 expression sheet for the exact same character at the same 3/4 angle as the master, each bust portrait from top of ahoge through collar and bow, identical face/base silhouette/scale/costume, no borders or overlap, generously sized profiles, clean ivory paper. Expressions by rows left to right. Top: (1) CALM, attentive open eyes, tiny closed smile; (2) HAPPY, bright eyes and familiar wide open smile; (3) SMUG, one lifted brow, little off-center grin, eyes open. Middle: (4) SURPRISED, both brows up, round mouth; (5) ANNOYED, slight brow furrow and pursed lip, hands omitted; (6) SHY, diverted gaze, slight pink cheek hatch, small closed lip. Bottom: (7) SAD, brows raised in center, eyes lowered, slight frown; (8) SLEEPY, heavy half-lids, soft little yawn; (9) EXCITED, lifted brows and wide bright eyes, grin, leaning in. Visually distinct emotions. All must retain the rounded chin, blue oval eyes, right low side tuft and visible tiny star on viewer's left. Add only the specified clean uppercase single-word labels, no title. Warm white blank backdrop, no decorations.
```

#### 04-head-details

```text
A landscape technical close-up sheet, exactly five carefully drawn illustrations with strict alignment and room. Upper row, three head-only drawings, full crown and neck, same size: FRONT straight ahead, RIGHT PROFILE nose pointing to viewer right with tuft and ear visible on near side, BACK view (her right-side tuft appears at viewer's right); natural softly open gaze where visible. Lower row: two large evidence drawings of details: a single enlarged blue iris within eyelids complete with eyebrow, showing upper dark limbal ring, slate middle, aqua bottom, black oval pupil and simple round catchlights; and a side closeup showing the right ear, cheek lock in front, tiny gold stud joined to little five-point pendant, dark band behind ear gathering short outward-curled tuft. Keep curved hair ribbon thinner and closer to crown, segmented triangular part with curved central bangs. Clearly maintain the same head shape as generated master and supplied original portrait. Warm paper neutral background, no icons or text except optional FRONT, RIGHT, BACK directly under upper row, no decorative frame. Technical reference clarity with original gentle ink style.
```

#### 05-wardrobe-props

```text
Create a landscape garment breakdown flat-lay and material reference, no people, parts visually match the master. Top row exactly three separate complete garment flats: warm cream pointed-collar button-up blouse with cuffs, dusty blue roomy open V cardigan with four matte cocoa buttons along garment's left (viewer right in front), two low square pockets plus ribbed cuffs and hem, deep gray-purple straight pleat skirt with waistband and knee-length shape. Bottom row exactly four evenly spaced clusters: wide cocoa two-tailed ribbon bow; cream ankle sock and brown penny loafer side-by-side; tiny antique gold star dangler with stud and link plus dark brown hair tie; navy notebook shown closed with central gold Saturn and fine gold border and cloth tab, and a slightly open same notebook showing cream ruled pages with simple sketch of Saturn. Use clear large drawings, natural textile shading, sensible scale by group. On bottommost strip show exactly eight plain square solid swatches, sampled visually in this order: smoky gray lavender hair, dusty slate-blue knit, gray-violet pleated twill, ivory cotton, matte cocoa brown fabric, slate blue iris, warm gold, pale peach skin. No lettering, no diagrams of a person, no extra items. Light warm ivory backdrop.
```

#### 06-poses

```text
A landscape 2 by 2 action and posture sheet, exactly four separate equally readable full-body studies, all in canonical outfit and exact master proportions, independently isolated on warm near-white. Top left: relaxed listening stand, weight over one foot, eyes on a friend, right arm holding her Saturn notebook against ribs and left hand slipping into a patch pocket. Top right: brisk campus walk, long enough stride for the edition, notebook tucked under right arm and other arm swinging. Bottom left: seated in profile 3/4 on a minimal simple light wooden stool, both feet touch ground, leaning over open navy notebook resting on lap, one hand holding notebook and one making an observation sketch with pencil, skirt respectfully covers thighs. Bottom right: lively astronomy-club explanation, notebook open in right-hand cradle, left index points upward with bent elbow, head and gaze follow the indicated point. Distinct readable silhouettes, balanced gestures, visible complete ahoge and footwear on every figure, clear hands, simple same book. Small labels LISTEN / WALK / SKETCH / EXPLAIN are the only text. Absolutely no scenery or surrounding props except stool and pencil. Preserve same age and clothing length across all attitudes.
```

#### 07-variants

```text
A landscape three-column outfit variant lineup of the exact same XiaoQing in same posture, neutral friendly face and full body scale, keep unchanged her right-side low tiny tuft, thin curved ahoge, exact eyes and round cheeks and five-point star drops. Three looks left to right with clean uppercase titles only: BASE, SUMMER, OBSERVING. BASE: exactly the master outfit with dusty navy cardigan, cream collared shirt, cocoa bow, smoky knee-length pleated skirt, ivory ankle socks and penny loafers, carries navy Saturn book. SUMMER: sleeves of cream collared blouse rolled neatly to elbow, cardigan removed, same cocoa bow, same pleated skirt, same ankle socks and loafers, book held loosely down. OBSERVING: slate-indigo matte hooded field jacket open, hood lies flat at back, cream collar and same cocoa bow visible, warm dark charcoal straight-leg trousers and brown weatherproof lace-up ankle boots, holds same navy Saturn notebook. These are mundane sensible student garments, same muted cozy palette and limited trim, same head silhouette and heights, no hats, logos, fantasy clothes or costume redesign. Full silhouettes from top strand to sole framed with space. Clean warm off-white no panels or scenery.
```

#### 08-summer-dress

以对应版本的中性全身立绘为姿势、头身比与画风参考，保持头、五官、发型、低侧束发与星星耳饰不变，换装为夏日连衣裙方案。

```text
Full-body front-facing orthographic standing illustration of the exact same XiaoQing in neutral relaxed A-pose (arms gently angled outward, open hands, calm warm closed smile) on a clean pure white background, preserving her exact face, eyes, hair, right low side tuft, curved ahoge, and gold star earring. Outfit: warm cream short-puff-sleeve cotton tea dress with vertical pintuck bodice, tiny wooden front placket buttons, neat misty-blue ribbon belt tied in a small bow at the waist, and a full three-tier flared midi A-line skirt with a misty-blue horizontal piping band between the lower tiers, delicate alternating misty-blue and antique-gold stars, tiny dots, and minimal constellation line embroidery along the bottom tier, a thin misty-blue border stripe, and a scalloped eyelet lace hem. A soft pale misty-blue knit cardigan sweater is draped casually over both shoulders and tied in a cozy knot at the center chest, with its two ribbed-cuff sleeves hanging neatly over the waist tie and the back body of the sweater peeking softly out behind both sides of the waist. Bare forearms, bare calves/ankles (no socks), and warm cocoa-brown flat ankle-strap Mary Jane shoes. Match the exact quiet warm anime cel-shaded linework and muted midtones of the reference.
```

### 局部修正

#### 非 Q 版 02 三视图

图像输入为这一页的初稿，校正正面扣位和背面呆毛方向。

```text
Use case: precise-object-edit. Asset type: technical art sheet. Reproduce the reference technical sheet very faithfully and make two small corrections only. In first figure labelled FRONT, there are five brown cardigan buttons. Remove the topmost brown button that is up beside her shirt and bow (roughly x=315, y=339); paint that small patch with matching slate-blue ribbing from the placket. Keep the remaining four lower brown buttons and their exact locations. Next, in the BACK third view only, reverse the direction of the slender ahoge strand above the skull so it bends toward viewer right; keep the little tied tuft on viewer right exactly as shown. Preserve four drawings, guide lines, labels in their exact spelling and locations, outfit, style, expression, composition and color. Render in same 3:2 landscape aspect with all surrounding margins retained.
```

#### 非 Q 版 07 服装变体

图像输入依次为这一页的初稿和 Q 版服装变体，统一两版夜观服的细米白帽绳和口袋扣件。

```text
Use case: precise-object-edit. Asset type: original-proportion three-column outfit lineup. First attachment is the target image. Preserve the entire sheet and its three named panels. Apply one local wardrobe correction to the third panel (OBSERVING) only: align the functional jacket details with the same character's chibi garment reference in the second attachment, whose third panel is the hardware reference. Keep the first attachment's non-chibi face, head and body proportions, stance and exact existing hood silhouette. Replace the two thick blue dangling straps and their tab hardware on the third figure's jacket with two fine cream hood cords, tiny muted brass tips or toggles at upper chest height, and clean slate-indigo facing. Retain the same two flap pockets with round muted brass snaps, neckline opening that shows the cocoa bow and cream shirt, modest front zipper, and upper-thigh hem. Keep hands, trousers, lace-up boots, Saturn notebook, hair, panels BASE and SUMMER, all three headings and background unchanged. Match the original linework, paper grain and muted colors. Full 3:2 sheet with no crop.
```

### 成书用校准图

图稿由内置 GPT Image 逐张绘制。PNG 保留生成尺寸，书用 WebP 以质量 96 编码。每轮按所列顺序输入参考图。下文的“前一轮”指同一编号上一次生成的 PNG。同名原稿指校准前的版本，其余编号引用已通过检查的稿件。

在 Pillow 副本上用颅顶至下巴的高度作等距横线，另标鞋底。像素坐标自上向下，忽略呆毛和鞋下阴影。全身比值为 (鞋底 − 颅顶) ÷ (下巴 − 颅顶)，坐姿与步行按图上垂直投影记录。背视下巴按同排正侧面的基线估测。逐幅并看原图与标尺，按比例、左右、面容、色调、服饰道具、解剖洁净度和构图余量检查。标准版范围 5.75–6.25，Q 版 2.65–2.95。半身记录可见头高，局部、静物与场景只评适用项。多视图依从左到右、从上到下排列。

以下公用段保留原文。把每条提示词中的方括号标记整行替换为对应段落即可还原输入。

**[lock]**

```text
Identity lock — the user's original XiaoQing, 20-year-old female sophomore astronomy student. Smoky low-chroma gray lavender #898193 full round chin-length bob with soft flipped ends, segmented bangs exposing a little triangle of forehead. Exactly ONE fine low ahoge curving toward HER right (image left in front and 3/4, image right from behind). One tiny low tied outward-flicking tuft with a simple dark brown band BELOW AND BEHIND HER RIGHT EAR ONLY (viewer left in front, right-facing profile and 3/4, viewer right on rear view), one curved longer cheek lock to collar on that side. No second tie. Broad soft cheeks, short rounded chin, dot nose, bold curved black upper lashes, big oval blue eyes #649CBD with dark slate tops, light blue lower pools, round glints, warm peach skin #F4D2BC and faint diagonal blush. No makeup, pointed jaw or bright purple. Matching matte antique gold #D8AA59 round studs with small ring and 10 mm dangling five-point star on both ears, far ear may hide under hair. Design color keys when present: cardigan #52627C, pleats #555461, blouse and socks #F4EBDD, cocoa bow and loafers #806457, summer mist blue #9EB3C8. Notebook when specified: A5 navy #30374B cloth hardback, fine gilt border and centered gold Saturn with rings, cream page block, narrow ochre ribbon, no binding rings.
```

**[base]**

```text
Campus uniform: cream pointed cotton collar tucked shirt, wide cocoa two-tailed bow, open dropped-shoulder dusty blue hip-length rib-trim cardigan, two low square patch pockets, exactly FOUR small matte brown buttons on her left placket (viewer right in front) spaced waist to hem, buttonholes opposite, charcoal violet knee-length pleated skirt, ivory ankle socks, flat brown penny loafers.
```

**[style]**

```text
Quiet Japanese animation model-book illustration on uniform warm ivory #FAF6F0 paper, delicate fine warm dark brown ink contours, restrained flat cel shade, very slight printed paper fiber texture, soft muted midtones, matte, no hard black, pure white, oily highlights, frame, watermark or extraneous text. Preserve the supplied original drawings' exact line character.
```

**[dress]**

```text
Match the reference dress exactly: ivory tea dress, round neck, fine vertical pintucks and line of small buttons on bodice, short puff sleeves with bands, thin mist blue waist ribbon bow with two trailing ends, three gathered accordion-pleated tiers to just below knee, narrow mist blue piping, embroidered mist-blue and antique gold stars and fine dotted constellation paths above scalloped lace hem. Light mist blue #9EB3C8 knit cardigan draped over shoulders, sleeves knotted on chest with hanging ribbed cuffs, back panel falling naturally behind waist. Bare ankles, warm brown single-strap buckle Mary Janes.
```

#### R01 · `standard/01-key-visual.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 | 20 / 282 / 1525 | 262 | 5.744 | 17.41% |
| R01a | 74 / 297 / 1510 | 223 | 6.439 | 15.53% |
| R01b 定稿 | 51 / 298 / 1510 | 247 | 5.907 | 16.93% |

**定稿检查**　正面偏右，画左单扎与低弧同向。双档蓝眼、圆颊和短下巴清楚，暖纸低彩。挥手五指分离，四扣、书封金线、土星与书签齐备。鞋底和呆毛均留纸边。首稿 6.44，三颗可见扣，第二轮验收。

**R01a**　同名原稿 → `docs/assets/xiaoqing-full-body.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: identity-preserve. Edit image 1 for the definitive print key art. Image 2 is the original body and gesture reference, 3 is face and hair authority, 4 garment details. Vertical 2:3. Redraw the same single figure, same joyful open smile and three-quarter face to image right, exact left hand raised in a five-finger wave on viewer right, right arm cradling the closed Saturn notebook with the cover visible to viewer left. Same relaxed stance with one knee bent.
Precise adjustment: refine the head a little smaller relative to the body, natural university student EXACTLY 6.00 head heights, measured from crown excluding stray hair to sole. Hair dome to chin exactly 1/6 of her height. For a 1536 high page aim crown y=66, chin y=300, soles y=1470, natural shoulders, relaxed hips, skirt near the knee. Enough empty paper above the ahoge and beneath both loafers. No guides, type, or props beyond book.
[lock]
[base]
[style]
```

**R01b**　前一轮 R01a → 同名原稿 → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png` → `docs/assets/xiaoqing-full-body.png`

```text
Use case: identity-preserve. Precise correction ONLY to image 1. Preserve the whole page and illustration exactly including margin, pose, face and clothing with two corrections:
1. Enlarge the head in image 1 very slightly (7% bigger head, same neck join at y=300, hair dome moves up by 16 pixels toward y=58). The head should be halfway in size between references 1 and 2. This gives exactly 6 head heights in the standing figure (head from crown to chin excluding the small wispy hair, 16.67% of height).
2. Add one small brown top button on the viewer-right blue placket just above the current three, next to the book at waist level. All FOUR round brown buttons visible. No other changes. As in 1: 2:3 portrait, single joyful three-quarter student waving with five fingers on the right, holding closed Saturn book on viewer left, open smile. 2 & 5 show original pose, 3 face, 4 clothing construction. No lettering or guide lines.
[lock]
[base]
[style]
```

#### R02 · `standard/02-turnaround.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 · 1 | 71 / 237 / 997 | 166 | 5.578 | 17.93% |
| 原稿 · 2 | 73 / 233 / 994 | 160 | 5.756 | 17.37% |
| 原稿 · 3 | 75 / 235 / 994 | 160 | 5.744 | 17.41% |
| 原稿 · 4 | 74 / 233 / 994 | 159 | 5.786 | 17.28% |
| R02a · 1 | 86 / 235 / 997 | 149 | 6.114 | 16.36% |
| R02a · 2 | 86 / 231 / 994 | 145 | 6.262 | 15.97% |
| R02a · 3 | 86 / 233 / 994 | 147 | 6.177 | 16.19% |
| R02a · 4 | 87 / 231 / 995 | 144 | 6.306 | 15.86% |
| R02b 定稿 · 1 | 86 / 238 / 997 | 152 | 5.993 | 16.68% |
| R02b 定稿 · 2 | 86 / 234 / 994 | 148 | 6.135 | 16.30% |
| R02b 定稿 · 3 | 86 / 235 / 994 | 149 | 6.094 | 16.41% |
| R02b 定稿 · 4 | 86 / 235 / 999 | 149 | 6.128 | 16.32% |

**定稿检查**　四视图共用颅顶、肩、腰和膝位，颅顶 y86。下巴轮廓跨度 4 px，鞋底外缘跨度 5 px。背面以下巴共线位置估算。侧面露右星坠，背面呆毛与单扎转至画右。正面与 3/4 四扣清晰，脸色、褶裙和手型统一，标签完整。

**R02a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → 同名原稿 → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png` → `docs/character-design/local/raw-png/sheets/standard/05-wardrobe-props.png`

```text
Use case: identity-preserve. Make one landscape 3:2 professional animation turnaround of EXACTLY the university student in 1, same 6.0 head proportions. Edit the old sheet 2: REDUCE size of all four heads slightly by ~5 percent relative to their bodies. 3 defines the face, hair and orientations. 4 defines clothing construction.
Exactly four complete separate orthographic poses uniformly spaced in one row: straight FRONT, her RIGHT profile facing page right with one eye, straight BACK, right-facing THREE QUARTER. Small simple uppercase labels above in that order. Same neutral standing stance, hands empty down, relaxed, feet level, subtle closed smile. Plain back with one small tuft behind her right ear on image RIGHT, single low ahoge curving toward image RIGHT in rear view only. Four visible brown buttons down the open cardigan in front and 3/4. Very pale horizontal guidelines. Fit the whole ahoges and soles with clear paper border.
Align precisely on shared horizontals in all views. For height 1024: crown y=80, chin y=232, shoulder y=260, waist y=397, knee y=716, shoe sole y=992. Each full figure 6.00 heads tall from crown excluding ahoge to sole. Retain soft adult proportions and knee-length pleats. No book, no waving.
[lock]
[base]
[style]
```

**R02b**　前一轮 R02a → 同名原稿 → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: identity-preserve. Carefully correct the first sheet, 3:2 landscape. The only desired change to 1 is making the FOUR heads a touch larger so they are exactly the same size, all crowns and chins strictly on the same horizontals. Target head size is precisely halfway between images 1 and 2: crown y=79, chin y=234, shoulder y=262, waist y=405, knee y=720, soles y=995 for 1024 px canvas, six heads standing height measured excluding cowlick. Copy image 1 from the neck down. Use #3 as the master for her 6.0 head figure, #4 for faces and reversed direction of back-view hair tuft and cowlick.
Preserve all 4 views in image 1: straight front, true right profile facing right, back with both tiny tied tuft and low cowlick towards image RIGHT, 3/4 facing image right. Four small buttons visible in first and last pose. Hands empty, simple standing turnaround. Exact same labels FRONT, RIGHT, BACK, THREE QUARTER above aligned figures. Keep feet on same ground. No book. Comfortable space around all four drawings.
[lock]
[base]
[style]
```

#### R03 · `standard/06-poses.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 · 1 | 22 / 165 / 750 | 143 | 5.091 | 19.64% |
| 原稿 · 2 | 21 / 164 / 739 | 143 | 5.021 | 19.92% |
| 原稿 · 3 | 845 / 1020 / 1512 | 175 | 3.811 | 26.24% |
| 原稿 · 4 | 763 / 901 / 1512 | 138 | 5.428 | 18.42% |
| R03a · 1 | 65 / 175 / 752 | 110 | 6.245 | 16.01% |
| R03a · 2 | 65 / 175 / 746 | 110 | 6.191 | 16.15% |
| R03a · 3 | 799 / 917 / 1503 | 118 | 5.966 | 16.76% |
| R03a · 4 | 793 / 899 / 1501 | 106 | 6.679 | 14.97% |
| R03b · 1 | 66 / 175 / 752 | 109 | 6.294 | 15.89% |
| R03b · 2 | 66 / 175 / 746 | 109 | 6.239 | 16.03% |
| R03b · 3 | 800 / 917 / 1503 | 117 | 6.009 | 16.64% |
| R03b · 4 | 792 / 903 / 1501 | 111 | 6.387 | 15.66% |
| R03c 定稿 · 1 | 63 / 178 / 752 | 115 | 5.991 | 16.69% |
| R03c 定稿 · 2 | 63 / 178 / 746 | 115 | 5.939 | 16.84% |
| R03c 定稿 · 3 | 800 / 917 / 1503 | 117 | 6.009 | 16.64% |
| R03c 定稿 · 4 | 788 / 904 / 1501 | 116 | 6.147 | 16.27% |

**定稿检查**　依次为倾听、赶路、高凳速记和讲解。四格单扎、星坠在画左，圆脸蓝眼，纸色柔和。倾听、讲解四扣可见，步行、速记前襟有遮挡。木凳、铅笔、开合两种土星本、握笔手与指尖均完整。第三轮统一头高到 115–117 px。

**R03a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → 同名原稿 → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: identity-preserve. Vertical 2:3 page, 2 by 2 pose sheet. Illustrate the university student of images 1 and 2 four times. Same EXACT adult six-head proportions, warm print paper and line quality as 1 & 2. Image 3 is action and page layout ONLY, correct all its oversized heads. Redraw with smaller heads to achieve the same 6 head heights from crown to sole in EACH panel. On 1024x1536 page, all FOUR separate figures should EACH measure ~704 pixels in height, with each head ~117 pixels from top of bob to chin. Same size heads, same scale, adult anime legs. Leave breathing room on ALL sides.
Top left LISTEN standing with closed navy Saturn notebook at her side, attentive. Top right WALK natural short step to right holding same book. Bottom left SKETCH sitting very high, lightly perched at the edge of a tall wooden drafting stool with her legs falling almost straight down to floor, holding an open Saturn notebook high and drawing in it with a pencil, eyes down. Sit up tall so same vertical height as EXPLAIN, same SMALL head. Bottom right EXPLAIN standing looking up, one index finger pointing to the stars on viewer right, open book on viewer left. Warm faces, same small tuft on the viewer's LEFT in ALL. Put just one small correctly spelled neat serif label at left of each drawing as specified, no border.
[lock]
[base]
[style]
```

**R03b**　前一轮 R03a → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png`

```text
Use case: identity-preserve. Edit only the sizes of the heads on sheet 1, maintaining absolutely everything else. Bottom right EXPLAIN head is slightly TOO SMALL. Enlarge the head there by 10%, keeping the neck in place and the crown lower than the upper row shoes. Match the SKETCH head height exactly, 117 pixels from crown to chin. Keep SKETCH absolutely unchanged. LISTEN and WALK have an ideal size or could be 2% bigger heads. 6.0 head tall adults in all four quadrants, same proportions as 2 and 3. Retain four cardigan buttons where visible, including at WALK. Identical arrangement, poses, high stool, open and closed Saturn books, waving folds and pencil, expressions, hands and labels LISTEN WALK SKETCH EXPLAIN in the same positions. Whole page 2:3 portrait with breathing room. Preserve reference 1 with maximum fidelity.
[lock]
[base]
[style]
```

**R03c**　前一轮 R03b → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png`

```text
Use case: identity-preserve. Correct drawing 1 with the following surgical edit. Make her head SLIGHTLY BIGGER in LISTEN, WALK and EXPLAIN; retain the SKETCH sitting pose absolutely unchanged. All heads must measure EXACTLY the same as the sketching girl's head from top of hair to chin. Aim a 5 percent larger head at TOP LEFT and TOP RIGHT, 6 percent larger head at BOTTOM RIGHT. Same round face. Same bodies from neck to feet as input 1. 6.0 heads in height for all 4 figures. The updated heads should now match proportions of references 2 and 3. Only a small 5 percent head size increase, keeping ALL other drawing details identical. Same vertical 2:3 illustration. Same layout and actions: top row LISTEN and WALK with closed books, bottom row SKETCH seated on high wooden stool with pencil and EXPLAIN pointing at the sky, both with open books. Four brown buttons on open cardigan where visible. Retain margins and text.
[lock]
[base]
[style]
```

#### R04 · `standard/07-variants.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 · 1 | 73 / 228 / 995 | 155 | 5.948 | 16.81% |
| 原稿 · 2 | 73 / 228 / 995 | 155 | 5.948 | 16.81% |
| 原稿 · 3 | 73 / 228 / 995 | 155 | 5.948 | 16.81% |
| R04a 定稿 · 1 | 73 / 228 / 995 | 155 | 5.948 | 16.81% |
| R04a 定稿 · 2 | 73 / 228 / 995 | 155 | 5.948 | 16.81% |
| R04a 定稿 · 3 | 73 / 228 / 996 | 155 | 5.955 | 16.79% |

**定稿检查**　三列颅顶 y73、下巴 y228、肩部约 y250、腰部约 y389，鞋底差 1 px。单扎和低弧在画左，脸与蓝眼一致，暖纸细线。基础服四扣，夏装肘边卷袖，夜观服细浅绳与暗金按扣翻袋。三只挥手五指完整，书与鞋未裁切。

**R04a**　同名原稿 → `docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: identity-preserve. Redraw the 3:2 landscape costume variants sheet 1 exactly with the definitive 6.0-head proportions, face and finish of 2 and 3, head reference 4. Important: retain the SAME exact head size and positioning as 1, already six heads tall measured from hair dome to sole with identical crown, chin, shoulders, waist and ground on common horizontals. Three matching open smiles, all with 5 fingers on waving hand and navy Saturn books with yellow ochre cloth bookmarks. Same labels BASE, SUMMER, OBSERVING at top in small elegant serif.
Left BASE: copy 2 exactly with FOUR clearly visible buttons, including the small one at waist close to the notebook. Center SUMMER: no cardigan, sleeves neatly rolled just to the elbow with a tab, same bow, skirt and shoes, book lowered. Right OBSERVING: deep slate blue zip-up hooded field coat with two thin cream drawcords, rectangular low flap pockets with a small matte antique gold snap each, same shirt and bow, long straight charcoal trousers and lace-up brown boots. Full body drawing in each third. Keep comfortable blank border around soles and labels.
[lock]
[base]
[style]
```

#### R05 · `standard/08-summer-dress.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 | 33 / 260 / 1256 | 227 | 5.388 | 18.56% |
| R05a 定稿 | 62 / 293 / 1496 | 231 | 6.208 | 16.11% |

**定稿检查**　正面仅画左低扎，双侧星坠。圆颊、蓝眼和哑光烟灰紫发，细棕线与纸纹。披肩的袖口结、薄腰结、竖褶、三层裙、双色星图、蕾丝波边和玛丽珍扣带均可辨。双手自然垂下，鞋底与呆毛完整。

**R05a**　`docs/character-design/local/raw-png/sheets/standard/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/standard/02-turnaround.png` → 同名原稿 → `docs/character-design/local/raw-png/sheets/standard/04-head-details.png`

```text
Use case: identity-preserve. Dress the adult student in images 1-2 in the EXACT summer dress from 3. Use the FRONT figure in 2 for her body size and relaxed standing pose. Use 4 to draw her face. Redraw 3 as a single 2:3 portrait full-body key art on warm paper with delicate soft brown lines, precise smoky gray hair as in 1 and matching soft cel texture. Replace the larger head in 3 with the correct 6.0 head natural college proportions of 1 and 2. From crown excluding ahoge to soles exactly six heads tall, 16.67% of standing height for the head. Aim crown y=60, chin y=295, soles y=1470 on 1536 high paper. Single full-length straight front, quiet closed smile, both relaxed hands down slightly away from skirt. Leave clear paper above ahoge and under soles. No notebook, lettering, border or guidelines.
[dress]
[lock]
[style]
```

#### R06 · `chibi/06-poses.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 · 1 | 19 / 180 / 519 | 161 | 3.106 | 32.20% |
| 原稿 · 2 | 19 / 180 / 515 | 161 | 3.081 | 32.46% |
| 原稿 · 3 | 562 / 750 / 1070 | 188 | 2.702 | 37.01% |
| 原稿 · 4 | 537 / 699 / 1068 | 162 | 3.278 | 30.51% |
| R06a · 1 | 25 / 226 / 524 | 201 | 2.483 | 40.28% |
| R06a · 2 | 25 / 228 / 523 | 203 | 2.453 | 40.76% |
| R06a · 3 | 560 / 766 / 1066 | 206 | 2.456 | 40.71% |
| R06a · 4 | 549 / 740 / 1063 | 191 | 2.691 | 37.16% |
| R06b 定稿 · 1 | 42 / 209 / 524 | 167 | 2.886 | 34.65% |
| R06b 定稿 · 2 | 43 / 210 / 523 | 167 | 2.874 | 34.79% |
| R06b 定稿 · 3 | 568 / 740 / 1067 | 172 | 2.901 | 34.47% |
| R06b 定稿 · 4 | 549 / 740 / 1063 | 191 | 2.691 | 37.16% |

**定稿检查**　动作次序同 R03。第二轮四格均在 Q 版区间。右耳星坠、单扎与贴颊发留在画左，眼底浅蓝，暖纸棕线。可见四扣，抱书、握笔和单指上举清楚。标签、凳腿、发梢和鞋底均完整。

**R06a**　同名原稿 → `docs/character-design/local/raw-png/sheets/chibi/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/chibi/02-turnaround.png`

```text
Use case: identity-preserve. Edit 1, the original landscape 4:3 chibi pose sheet. Exact same layout, labels and poses. Correct the head to body ratios: enlarge the head by about 12% relative to body on both top row drawings and bottom right. Shorten legs slightly to give all four a soft compact 2.80 head chibi shape. Keep the sitting drawing's head size as the good example and match all FOUR heads to it. Total height equals exactly 2.8 heads counting from top dome to shoe sole. Each head excluding the cowlick should be 36% of each figure's total height. Chibi model references 2-3 for same hair, eyes, costume and proportions.
Same LEVEL OF DETAIL: LISTEN and WALK on top holding a closed Saturn book, SKETCH bottom left sitting upright on wooden stool with pencil on open notebook, EXPLAIN at bottom right holding an open book and pointing upward. Four buttons visible on fronts where unobstructed. Neat plain small serif labels only. Ample warm paper at top and bottom, whole hands and feet inside.
[lock]
[base]
[style]
```

**R06b**　前一轮 R06a → 同名原稿 → `docs/character-design/local/raw-png/sheets/chibi/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/chibi/02-turnaround.png`

```text
Use case: identity-preserve. Exact surgical adjustment of the first chibi sheet. Make the heads midway in size between first and second reference. In sheet 1 reduce head size a little in top left, top right and bottom left by 10%, and keep the bottom right as is. This gives 2.8 heads. The FOUR ideal head heights are 180 pixels each in the 1448x1086 layout, measured from crown to chin in a full figure 505 px. Keep bodies, framing and poses. Same faces, hair and delicate paper-print detail as 3 and 4. Keep all small action tags LISTEN, WALK, SKETCH, EXPLAIN and accessories in drawings: closed Saturn books in upper panels, sitting with pencil on stool and pointing with open books below. No other changes. Same landscape 4:3, clear paper margins all around.
[lock]
[base]
[style]
```

#### R07 · `chibi/08-summer-dress.png`

| 稿件 | 颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- |
| 原稿 | 42 / 422 / 1245 | 380 | 3.166 | 31.59% |
| R07a | 160 / 570 / 1478 | 410 | 3.215 | 31.11% |
| R07b 定稿 | 76 / 576 / 1478 | 500 | 2.804 | 35.66% |

**定稿检查**　左侧低扎，低弧指向画左，双耳同款星坠。圆脸与两档眼色清楚，暖纸细棕线。系袖、腰带、星图、波浪边、赤踝鞋扣完整。简化的手型自然，头脚四周留纸。

**R07a**　同名原稿 → `docs/character-design/local/raw-png/sheets/chibi/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/chibi/02-turnaround.png` → `docs/character-design/local/raw-png/sheets/standard/08-summer-dress.png`

```text
Use case: identity-preserve. Redraw 1 as a single full chibi character model illustration on 2:3 vertical warm ivory paper. Use compact cute chibi proportions with just a 10% LARGER HEAD relative to figure 1 so exactly 2.80 heads high (crown to chin 36% of height excluding ahoge). Same gentle smile, straight FRONT standing with arms relaxed out, as in 1. Hair softer dusty gray lavender, precise warm thin chocolate contour matching the printed images 2 and 3, earthy muted colors. 4 shows authoritative garment and two dangling tiny matching stars. Retain every detail including blue piping, waist bow, warm lace and full embroidered constellation motif on skirt. All visible, leave comfortable paper above the ahoge and below the Mary Janes. No notebook, no labels or guidelines.
[dress]
[lock]
[style]
```

**R07b**　前一轮 R07a → `docs/character-design/local/raw-png/sheets/chibi/01-key-visual.png` → `docs/character-design/local/raw-png/sheets/chibi/02-turnaround.png`

```text
Use case: identity-preserve. Edit first image. **Make her head visibly BIGGER: enlarge the head with hair by 18% on the same body**. Hair dome should start much higher up in this portrait, at around y=80 instead of 160. Keep chin and shoulders where they are. Aim head width about 620 pixels across in a 1024 wide illustration, wider than skirt. Rounded cute 2.8 head chibi like 2 and 3. Keep the small body of image 1 and every detail in this drawing identical. Match her short gray-lavender hair, eyes, soft ink, warm white paper, star ear drops, both hands and pose. No objects, text or guide lines. Maintain the same portrait 2:3 aspect ratio with whitespace above cowlick and below soles.
[dress]
[lock]
[style]
```

#### R08–R10 · Q 版立绘、四视图与换装

三张图都用内置 GPT Image 校准。图像输入中的 06、08 分别指 `chibi/06-poses.png`、`chibi/08-summer-dress.png`。原稿和各轮人像用相同的颅顶、下巴、鞋底量法。定稿刻度图另用红色虚线标出颅顶加身高的 1/2.8 处。背面下巴取同排正面基线。下表的像素对应定稿 PNG，四视图和换装分别从左到右读。

| 图版 | 原稿头身 | 定稿颅顶 / 下巴 / 鞋底（px） | 头高（px） | 头身 | 头高占比 |
| --- | --- | --- | --- | --- | --- |
| R08b · [挥手](../sheets/chibi/01-key-visual.webp) | 3.010 | 102 / 503 / 1193 | 401 | 2.721 | 36.76% |
| R09d · [正面](../sheets/chibi/02-turnaround.webp) | 3.122 | 204 / 459 / 919 | 255 | 2.804 | 35.66% |
| R09d · 右侧 | 3.114 | 204 / 457 / 919 | 253 | 2.826 | 35.38% |
| R09d · 背面（下巴估测） | 3.111 | 204 / 459 / 919 | 255 | 2.804 | 35.66% |
| R09d · 斜侧 | 3.125 | 204 / 457 / 919 | 253 | 2.826 | 35.38% |
| R10d · [校园](../sheets/chibi/07-variants.webp) | 3.167 | 181 / 449 / 926 | 268 | 2.780 | 35.97% |
| R10d · 卷袖 | 3.170 | 181 / 449 / 926 | 268 | 2.780 | 35.97% |
| R10d · 夜观 | 3.177 | 181 / 449 / 926 | 268 | 2.780 | 35.97% |

**选图与套准**　R08a 为 2.698，选取更接近 2.8 的 R08b。R09a、R09e 偏短，R09b、R09c 的侧视偏长。R09d 正面的目标颏线为 y = 459.36，实线为 y = 459。以该列为基准，右侧和背面整列在空白间隙内等比放大约 0.14% 和 0.28%，斜侧整列上移 1 px，标题原位保留。R10a 偏短，R10b 偏长，R10c 接近上限。R10d 三人颅顶、下巴和鞋底均共线。PNG 保留生成画布尺寸，边缘连通的纸底调至 `#FAF6F0`。这三张 WebP 采用无损编码，质量参数 96，解码像素与 PNG 逐一相同。

**七项目检**　八个全身均在区间内。右耳后只有一束低扎，低弧呆毛与侧束在正面、右侧和斜侧朝画左，背视朝画右。灰紫短发、蓝眼的浅色下缘、圆颊、短下巴和桃色腮红与 06、08 一致。暖棕线和浅阴影清楚。挥手五指舒展，正面开衫四扣，星坠和土星本清晰。卷袖时本子垂在身侧，夜观服有浅帽绳、按扣和系带靴。四视角及三套换装的英文标题可读，呆毛、手和鞋底均有留白。

下列提示词中的 `[Q-id]`、`[Q-start]` 和 `[Q-book]` 按同名段落展开。`[Q-start]` 内也包含 `[Q-id]`。

**[Q-id]**

```text
Muted smoky gray lavender #898193 fluffy jaw-length bob with short flipped tips, separated bangs, little triangular forehead gap and a single longer curved lock framing her right cheek to collar. Exactly ONE low short side-tied tuft secured by a plain brown hair tie behind HER RIGHT ear and one low slim arched ahoge curving toward HER RIGHT: both appear on viewer LEFT in front, right profile facing right and three-quarter, viewer RIGHT in rear view. No second tie. Rounded cheeks, short soft chin, dot nose, thick rounded dark upper lashes, large oval blue eyes #649CBD dark above pale below with round catchlights, warm peach skin #F4D2BC and subtle diagonal blush. Each visible ear has one muted old-gold #D8AA59 five-pointed star drop with a tiny round stud and link. Mist blue #52627C cardigan with exactly four wood buttons down one placket, #555461 dark pleated skirt, ivory #F4EBDD shirt and slouched socks, brown bow and loafers #806457 in base look. Clean warm brown fine ink, delicate cel shadows, low contrast, extremely light paper fibers, even warm ivory paper #FAF6F0 to all edges. No frame, grid, lines in background, guide marks, watermarks or additional elements. Keep all ahoges and shoes inside the canvas.
```

**[Q-start]**

```text
Use case: identity-preserve. Edit image 1. Images 2 and 3 show the EXACT compact body proportions, rendering and color reference, first the pose sheet, then the dress. Redraw the full figure(s) of XiaoQing, a 20-year-old astronomy student in a Japanese chibi character art book. The first image is too tall below the chin. Shorten the torso, skirt and legs as a unit and round out the head. The distance from the dome of her hair EXCLUDING the ahoge to chin must measure precisely 35.7 percent of the distance from dome to soles, i.e. 2.80 heads total, only 1.80 heads below the chin. Keep the same pose(s) and expression(s) as image 1. [Q-id]
```

**[Q-book]**

```text
A5 navy #30374B cloth hardcover observing notebook, thin gold border and centered gold Saturn, ivory pages, narrow ochre bookmark, no rings.
```

**R08a**　01 原稿、06、08

```text
[Q-start]
Square character key visual. One full figure only, centered with breathing room top and bottom. Keep same happy open smile, three-quarter turn to viewer right, waving five-fingered hand and opposite arm hugging her book. Crossed ankle pose with soft short legs. On a 1254 square canvas use dome at y=67, chin y=470, soles y=1195. No lettering. [Q-book]
```

**R08b**　R08a

```text
Use case: identity-preserve. One specific local edit to this production character sheet of XiaoQing, 20 year old astronomy student. The character is 2.69 heads tall and should be 2.80 heads tall. Make her just a hair taller by lengthening her legs a tiny amount, keeping the crossed pose, leave minimal ground margin under her shoes without cropping anything. Keep her upper body and head at the existing position, do not change the face or expression. Preserve the four wood buttons, five distinct fingers on waving hand and gold Saturn. Preserve the exact same number of figures, their faces, hands, clothing, perspectives and letters, the exact canvas dimensions, colors and paper. All standing on exactly the same baseline at precisely identical heights. Preserve these existing features: [Q-id] [Q-book]
```

**R09a**　02 原稿、06、08

```text
[Q-start]
Wide landscape 3:2 technical turnaround, exactly FOUR fully separated full figures side by side, same standing relaxed A-pose, no book. Keep the front, right profile facing viewer right, back and three-quarter views and their four small English headers exactly "FRONT", "RIGHT", "BACK", "THREE QUARTER". Absolutely equal height and equal head sizes in all four columns. Align crowns, chins, necklines, shoulders, waists, hems and soles on exact same invisible horizontal registration lines. On a 1536 by 1024 image place every crown at y=139, chin at y=423 and bottom of shoes at y=934. Each head is large and round, full height is 2.8 heads; shorten legs! All four buttons visible on front cardigan. No drop shadows or horizontal rules.
```

**R09b**　R09a、06、08

```text
Use case: identity-preserve. Make a precision edit ONLY to the relative height of the existing figures on the first sheet. All four are too squat at 2.52 heads tall. KEEP the four heads, eyes, smiling expressions, ears, hair and shoes identical and extend ONLY the bodies BELOW the chins by 17%, adding 76 pixels of extra height to each figure. Lengthen the cardigan, skirt and legs a little each. Final proportions exactly 2.8 heads: crown to chin 274 pixels, chin to soles 493 pixels. Move the heads up to give space for this growth. Put all four hair domes at y=160 just under the headings, all chins at y=434, all soles at y=927. Precisely aligned front, right profile, back, three-quarter sheet on landscape 1536x1024, equal horizontal spacing, retain the exact English headings. No marks.  Images 2 and 3 are the target proportions and paper finish. [Q-id]
```

**R09c**　R09a、R09b

```text
Use case: identity-preserve. Precision character model sheet for XiaoQing, 20 year old astronomy student. Landscape 3:2. Same figures, poses, layout, blank warm ivory, costumes, accessories, and existing fine ink. Target 2.8 heads tall for each, 35.7% hair dome to chin excluding ahoge, perfectly aligned. Use the exact large HEADS of reference 1 (274 pixels from dome to chin) and the exact BODIES of reference 2 from chin to sole (495 pixels). Join the heads of image 1 to the collars of image 2. Heads just slightly taller and rounder than image 2. Align the dimensions on ALL FOUR views: top of hair dome y=184, chin y=458, soles y=953. Clean FRONT, RIGHT, BACK, THREE QUARTER English headers above each girl. No shadows, no lines. FOUR visible cardigan buttons in front view. [Q-id]
```

**R09d**　R09b

```text
Use case: identity-preserve. One specific local edit to this production character sheet of XiaoQing, 20 year old astronomy student. Keep the head and upper body EXACTLY the same. Make each of her legs just a little shorter: take some length out of the white socks and out of the exposed calves just below the knees. Raise all shoes by a little, about half a shoe length (36 pixels). Final height 2.8 heads instead of 2.94. Please keep the white space above hair, exact heads as-is, four wood buttons, and clean separate four views. Preserve the exact same number of figures, their faces, hands, clothing, perspectives and letters, the exact canvas dimensions, colors and paper. All standing on exactly the same baseline at precisely identical heights. Preserve these existing features: [Q-id]
```

**R09e**　R09a

```text
Use case: identity-preserve. One specific local edit to this production character sheet of XiaoQing, 20 year old astronomy student. Leave the entire top 70% of the sheet pixel-identical. Lengthen SHORT SKIRTS a little by one inch and legs a little, about 14% longer below skirt, keeping her proportions very cute and compact. Skirt hems must fall at y=795 immediately above her knees, flats sit on the same baseline at y=982. Total height is 2.8 heads. Do not make the heads any smaller or larger; the four faces, bows and bodies remain exactly as in the reference. Preserve the exact same number of figures, their faces, hands, clothing, perspectives and letters, the exact canvas dimensions, colors and paper. All standing on exactly the same baseline at precisely identical heights. Preserve these existing features: [Q-id]
```

**R10a**　07 原稿、06、08

```text
[Q-start]
Landscape 3:2, preserve three full-body wardrobe variants from image 1, each waving with five fingers and smiling, with three small English headings "BASE", "SUMMER", "OBSERVING". Keep BASE hugging book in cardigan, SUMMER holding the book down by her side wearing rolled ivory shirt sleeves without cardigan, OBSERVING hugging book in blue hooded parka with fine cream drawstrings, flap pockets with antique brass snaps, dark pants and lace-up boots. Keep faces, heads, poses and shoes registered precisely on the same horizontal levels, with the SAME proportions. On 1536 by 1024 sheet place all three domes y=119, all chins y=419 and all soles y=959. [Q-book]
```

**R10b**　R10a、06、08

```text
Use case: identity-preserve. Make a precision edit ONLY to the relative height of the existing figures on the first sheet. Preserve the three waving outfits in image 1 exactly. ALL THREE heads are a little oversized. SHRINK JUST THEIR HEADS smoothly by 9%, with the chin and collars fixed, so that the crown of each head sits lower, leaving a slightly larger gap above the hair. Match all hair domes, chins and soles exactly across the three. Maintain the same body sizes and heights below the neck, poses, clothes, expressions, accessories and hands as image 1. Final target 2.80 heads total (35.7% of full height from dome to chin). Keep the headers BASE, SUMMER, OBSERVING. Same 1536x1024 landscape paper.  Images 2 and 3 are the target proportions and paper finish. [Q-id] [Q-book]
```

**R10c**　R10a、R10b

```text
Use case: identity-preserve. Precision character model sheet for XiaoQing, 20 year old astronomy student. Landscape 3:2. Same figures, poses, layout, blank warm ivory, costumes, accessories, and existing fine ink. Target 2.8 heads tall for each, 35.7% hair dome to chin excluding ahoge, perfectly aligned. This is a precision edit of the heads ONLY: choose the exact mid-way head size between the two references. Slightly larger than the second, slightly smaller than the first. In these 1536x1024 images head heights are 310 and 262. The target head height is 286 pixels. Maintain the same expressions and large oval blue eyes. All three domes of the hair at y=169, chins y=455, bottom of soles at y=970. KEEP BASE, SUMMER and OBSERVING headers. Preserve waving poses, hands and original costume details exactly. [Q-book] [Q-id]
```

**R10d**　R10c

```text
Use case: identity-preserve. One specific local edit to this production character sheet of XiaoQing, 20 year old astronomy student. Keep the whole of each character from the top of the hair all the way down to the skirt hem completely unmodified. Give all three figures slightly shorter legs below the knees, raising the feet by about 35 pixels. Chibi style with cute short calves, three boots or shoes pairs precisely aligned along y=934. Aim for 2.8 heads from crown to shoes. Preserve the small gold five-pointed star earrings, all four cardigan buttons, the three different outfits, the five softly splayed fingers waving and the gold ringed Saturn notebooks. Preserve the exact same number of figures, their faces, hands, clothing, perspectives and letters, the exact canvas dimensions, colors and paper. All standing on exactly the same baseline at precisely identical heights. Preserve these existing features: [Q-id] [Q-book]
```

## 观测站网页场景图

观测站的图片都用 PC-98 像素风。每张图的提示词由三段拼成：先写[人设约束](#人设约束)，再写[这类图片的要求](#各类图片的要求)，最后写下面对应场景的提示词。场景提示词决定地点、光线、服装、手持道具和动作。图像输入依次为[非 Q 版主立绘](../sheets/standard/01-key-visual.webp)、[头部设定](../sheets/standard/04-head-details.webp)和这张图的构图底图。

### 场景插画

#### club

```text
Use case: identity-preserve. Reimagine the supplied official XiaoQing illustration as an original widescreen 16:9 in-game environmental scene, polished 1990s Japanese PC-98 pixel art adventure game background, visible purposeful square pixels at native 480x270, hand-dithered light, clean confident outlines and art-directed clusters, painterly pixel scenery. Young adult Chinese astronomy student XiaoQing: grey-lavender bob with little side ponytail, curved ahoge, blue eyes, gold dangling star earring, ivory blouse, cocoa ribbon bow and navy cardigan; natural young adult proportions in medium wide shot, occupies the right-hand portion of the image. Evening rooftop university astronomy club. Huge indigo sky with warm apricot sunset low on the horizon, dome of a campus observatory far left, atmospheric silhouettes of trees and dormitory windows, foreground railing, small wood crate of star charts, a handsome white Dobsonian reflector on low wooden azimuth mount right. XiaoQing in right middle beside scope with a sky notebook, looking back with a little smile. The left half is quiet open dusk sky and distant campus for design overlays. Beautiful orange rim lighting, restrained palette of inky indigo, lavender, peach, amber. The star scene should be beautiful enough as the key art of a cozy indie game. Edge-to-edge single finished composition. No text, borders, UI, signatures, watermarks, or logos.
```

#### desk

```text
Use case: identity-preserve. Reimagine the supplied official XiaoQing illustration as an original widescreen 16:9 in-game environmental scene, polished 1990s Japanese PC-98 pixel art adventure game background, visible purposeful square pixels at native 480x270, hand-dithered light, clean confident outlines and art-directed clusters, painterly pixel scenery. Young adult Chinese astronomy student XiaoQing: grey-lavender bob with little side ponytail, curved ahoge, blue eyes, gold dangling star earring, ivory blouse, cocoa ribbon bow and navy cardigan; natural young adult proportions in medium wide shot, occupies the right-hand portion of the image. The four-person Chinese university dorm study corner, low warm brass lamp, blue evening through tall window, a book stack, lo-fi music headphones, tiny framed photo of a black-and-white cat pinned to noticeboard. XiaoQing sitting at a wooden desk on the right with a notebook and laptop glancing at camera. Warm caramel and indigo, cosy and intimate, good silhouette. Edge-to-edge single finished composition. No text, borders, UI, signatures, watermarks, or logos.
```

#### classroom

```text
Use case: identity-preserve. Reimagine the supplied official XiaoQing illustration as an original widescreen 16:9 in-game environmental scene, polished 1990s Japanese PC-98 pixel art adventure game background, visible purposeful square pixels at native 480x270, hand-dithered light, clean confident outlines and art-directed clusters, painterly pixel scenery. Young adult Chinese astronomy student XiaoQing: grey-lavender bob with little side ponytail, curved ahoge, blue eyes, gold dangling star earring, ivory blouse, cocoa ribbon bow and navy cardigan; natural young adult proportions in medium wide shot, occupies the right-hand portion of the image. A sunlit university physics lecture room, pale blue-green chalkboard and an optics apparatus, other desks and tall windows with treetops. XiaoQing on right at her desk leaning on one hand with a pencil in her observation notebook, bright natural day. Warm cream, sage, powder blue, cool shadow. Edge-to-edge single finished composition. No text, borders, UI, signatures, watermarks, or logos.
```

#### rest

```text
Use case: identity-preserve. Reimagine the supplied official XiaoQing illustration as an original widescreen 16:9 in-game environmental scene, polished 1990s Japanese PC-98 pixel art adventure game background, visible purposeful square pixels at native 480x270, hand-dithered light, clean confident outlines and art-directed clusters, painterly pixel scenery. Young adult Chinese astronomy student XiaoQing: grey-lavender bob with little side ponytail, curved ahoge, blue eyes, gold dangling star earring, ivory blouse, cocoa ribbon bow and navy cardigan; natural young adult proportions in medium wide shot, occupies the right-hand portion of the image. Quiet night in one corner of a four-person university dorm. XiaoQing asleep on her side with closed eyes on the right of the image in a wooden bunk bed with white pillow and deep blue quilt, face and recognisable lavender hair visible. A tiny alarm clock, star chart, curtain and cool blue moonlight through slats. Moonlight blue and desaturated violets. Edge-to-edge single finished composition. No text, borders, UI, signatures, watermarks, or logos.
```

#### meal

```text
Use case: identity-preserve. Reimagine the supplied official XiaoQing illustration as an original widescreen 16:9 in-game environmental scene, polished 1990s Japanese PC-98 pixel art adventure game background, visible purposeful square pixels at native 480x270, hand-dithered light, clean confident outlines and art-directed clusters, painterly pixel scenery. Young adult Chinese astronomy student XiaoQing: grey-lavender bob with little side ponytail, curved ahoge, blue eyes, gold dangling star earring, ivory blouse, cocoa ribbon bow and navy cardigan; natural young adult proportions in medium wide shot, occupies the right-hand portion of the image. A lively Chinese university dining hall on an ordinary school day. Sunlight and simple rows of worn canteen tables in background, tantalising tray of sweet-and-sour pork, rice and vegetables in foreground. XiaoQing on right with chopsticks smiling above her lunch. Warm amber and cool jade shadows. Edge-to-edge single finished composition. No text, borders, UI, signatures, watermarks, or logos.
```

### 头像与追番图

#### portraits

```text
Identity-preserve. A single horizontal 3-column by 1-row game dialogue portrait sprite atlas on a transparent background for a Japanese PC-98 pixel adventure. Three bust portraits of the SAME young adult XiaoQing from reference, front-facing, shoulder-cropped on the same bottom baseline. Left: open-eyed friendly half-smile. Center: startled wide blue eyes and open round mouth, a tiny sweat bead. Right: eyes closed, cheerful cheeky grin. Equal sized portraits centered exactly at 1/6, 1/2 and 5/6 of canvas width, gaps clear between silhouettes, identical outfit and tightly matching scale. Grey lavender bob with little low side ponytail, ahoge, gold five-point star earring, navy cardigan, brown bow, ivory collar. Strong crisp hand-placed pixels and simplified 32-color palette, meant to remain legible as tiny 64x64 visual novel dialogue portraits. Tight framing on head and shoulders. No boxes, letters, decorative marks, captions or borders. Atlas ratio 3:1.
```

#### anime

```text
Identity-preserve. Original widescreen 16:9 polished PC-98 pixel-art adventure game illustration. Night after lights out in a four-person Chinese university dorm. Young adult astronomy sophomore XiaoQing from the supplied reference has a recognisable gray-lavender short bob, side ponytail and ahoge, blue eyes and gold star earring. She is awake on the right, comfortably propped on a pillow in her upper bunk and smiling at an anime on her phone in landscape orientation, wearing a cream pajama shirt and wearing earbuds. The soft glowing phone screen faces HER, light on her happy face. Folded navy quilt, dim blue slats, glimpse of the curtained other bunks and a small star map to the left. Intimate lowered voices, silver moonlight, peach screen glow on cheek, restrained indigo, lavender and cream palette. Hand-placed pixel clusters, strong clean silhouettes and purposeful dithering, visual novel game art, same campus as the official XiaoQing. Use whole width for a single immersive scene, head fully in frame, no text, panel, UI or signature.
```

### 互动四格

格子顺序为左上待机、右上惊讶、左下分享、右下抗议。四格的动作分别对应网页中的互动文案。

#### club

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. astronomy club rooftop at sunset. Warm amber rim light on the indigo and violet outlines. Show from mid thigh upward, standing, a small dark star notebook or pencil in hand. Left upper: peacefully writing in star notebook, eyes towards the telescope. Right upper: startled, clutching the book tight to chest, eyes wide. Left lower: visibly delighted, starts pointing high into the sky with free hand, smiling at viewer. Right lower: mildly exasperated, holds notebook close and points a warning pencil at viewer with a scolding pout. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### desk

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. dorm, navy school cardigan and ribbon with amber desk-lamp light. Seated waist-up, front three-quarter, both hands above waist, carry only handheld props; no furniture. Left upper: pen in hand, absorbed in writing in a small notebook. Right upper: jolts, pencil hand drawn up and blue eyes round. Left lower: smiles broadly, holds up a small photo of a black-and-white cat to show viewer. Right lower: squeezes notebook to chest, looks at viewer with raised eyebrow and mock-annoyed pout. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### classroom

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. in a physics classroom in warm daylight in navy cardigan. Waist-up, both hands visible within cell. No furniture, carries small notebook and pencil. Left upper: studying a small open physics notebook, eyes down, thoughtful. Right upper: suddenly looks up, shoulders raised and pencil hand interrupted. Left lower: smiles with curious eyes, holds a triangular clear optical prism up to the light. Right lower: leans a little toward viewer, obvious finger-to-lips shush gesture, mildly stern look. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### meal

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. in university canteen in navy cardigan. Seated waist-up holding a small white bowl of rice and reddish sweet-and-sour pork, and chopsticks. No tables or furniture. Warm afternoon light. Left upper: cheerfully eating from rice bowl, looking down. Right upper: freezes in surprise, raised eyebrows, a piece of pork held halfway up in her chopsticks. Left lower: amused grin, offers a piece with chopsticks toward viewer. Right lower: tucks the bowl against her chest protectively, moves chopsticks away and gives a comical suspicious side-eye. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### rest

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. moonlit bunk with blue and lavender shadows. Each foreground character is bundled together with HER blue quilt and white pillow; compact and self-contained. Her pajama collar may be ivory. No furniture or bunk rails. Left upper: visibly lying horizontally fast asleep on a white pillow, face turned toward viewer, blue quilt burrito. Right upper: peeks with ONE eye above the quilt, still lying down. Left lower: dreamily smiles, nestles face against pillow and tugs the quilt up with one hand. Right lower: very distinctly SITTING UPRIGHT with dishevelled hair and crossed-looking sleepy face, blue quilt bundled around her shoulders, hugs pillow against chest. Keep seated figure short and compact. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### anime

```text
Image 1 is the identity, pixel style, palette and outfit reference for XiaoQing, the same 20-year-old astronomy student with grey-lavender bob, ahoge and tiny side ponytail, blue eyes and a gold star earring. Generate a professional TRANSPARENT 2-by-2 expression-and-gesture SPRITE ATLAS. Four separate cutouts of the same person, one centered in each exact quadrant of a square canvas, in reading order. in ivory printed pajama top at night, blue blanket over lap and wired earbuds; cool moonlight with peach phone glow. Waist-up foreground cutout holding her handheld phone, no bed rails, no furnishings. Left upper: leaning back looking at phone held landscape, absorbed by the episode. Right upper: suddenly glances at viewer, startled, one earbud lifted with a hand. Left lower: eyes sparkling, quietly laughing, turns phone outward so viewer can see the little colorful screen. Right lower: hides the screen against her chest, eyebrow raised, gives a fierce little hush. All four frames have the same pixel scale, clothing, head size and facing direction. Draw each as game-quality Japanese PC-98 adventure pixel art, expressive large distinct eyes, crisp clusters and dithered shadows, matching the source illustration. Keep entire hair and arms in each cell, with transparent space above the head and left and right and a gap between rows. Use identical baseline for all four busts, clean horizontal waist crop. Fill each cell generously. True transparent alpha everywhere around the silhouette. Absolutely no background, decorative symbols, grid, dividing lines, cast shadows, text, labels, panel or watermarks.
```

#### campus

```text
Reference 1 supplies the EXACT girl XiaoQing, face, blue eyes, purple bob and small tied side tuft, antenna curl, gold star earring, pixel ink style, framing, and example 2x2 grid. Generate ONE square transparent visual novel actor sheet, four different waist-up poses in a perfect equal 2x2 arrangement, one person per cell, even gutters, head centered and almost same height/position across all four, flat cutoff at waist, bottom margin 4%. No cut hairs at cell borders. Different hand movements and expressions. She wears her navy cardigan, rust bow, canvas satchel and holds a folded mint campus map. IDLE studying her map puzzled, STARTLED looking up clutching map upside down with both hands, SHARING unfolds it and points to a little teaching-building symbol, PROTEST holds folded map to chest and points stubbornly sideways. Clear 1990s Japanese PC98 pixel clusters, expressive lineart, very close to reference. Real zero-alpha background. No outlines around silhouette except normal drawn dark contours, no labels, letters, floating marks, grids or scenery.
```

#### tea

```text
Reference 1 supplies the EXACT girl XiaoQing, face, blue eyes, purple bob and small tied side tuft, antenna curl, gold star earring, pixel ink style, framing, and example 2x2 grid. Generate ONE square transparent visual novel actor sheet, four different waist-up poses in a perfect equal 2x2 arrangement, one person per cell, even gutters, head centered and almost same height/position across all four, flat cutoff at waist, bottom margin 4%. No cut hairs at cell borders. Different hand movements and expressions. She wears her navy cardigan, white collar, rust ribbon. IDLE checking a caramel milk tea cup held against her chest, STARTLED quickly catching cup on a tilt, SHARING extending her cup to show a tiny star sticker on it, PROTEST playfully shields the straw and cup with her palm. Clear 1990s Japanese PC98 pixel clusters, expressive lineart, very close to reference. Real zero-alpha background. No outlines around silhouette except normal drawn dark contours, no labels, letters, floating marks, grids or scenery.
```

#### game

```text
Reference 1 supplies the EXACT girl XiaoQing, face, blue eyes, purple bob and small tied side tuft, antenna curl, gold star earring, pixel ink style, framing, and example 2x2 grid. Generate ONE square transparent visual novel actor sheet, four different waist-up poses in a perfect equal 2x2 arrangement, one person per cell, even gutters, head centered and almost same height/position across all four, flat cutoff at waist, bottom margin 4%. No cut hairs at cell borders. Different hand movements and expressions. She wears a loose teal hoodie, cream shirt, her gold star earrings; same short purple hair and blue eyes. IDLE concentrating on a small plum-colored handheld console, STARTLED frantically thumbs buttons wide-eyed, SHARING leans forward and turns the console towards viewer to show an original tiny cavern platform game, PROTEST stubbornly holds handheld close with puffed cheeks. Clear 1990s Japanese PC98 pixel clusters, expressive lineart, very close to reference. Real zero-alpha background. No outlines around silhouette except normal drawn dark contours, no labels, letters, floating marks, grids or scenery.
```

#### library

```text
Reference 1 supplies the EXACT girl XiaoQing, face, blue eyes, purple bob and small tied side tuft, antenna curl, gold star earring, pixel ink style, framing, and example 2x2 grid. Generate ONE square transparent visual novel actor sheet, four different waist-up poses in a perfect equal 2x2 arrangement, one person per cell, even gutters, head centered and almost same height/position across all four, flat cutoff at waist, bottom margin 4%. No cut hairs at cell borders. Different hand movements and expressions. She wears a warm ivory cable-knit cardigan, navy collar, star earrings. IDLE reading a green-cloth history volume with one finger marking a page, STARTLED peers over the book rim, SHARING holds it open and points at a folded antique city plan inside, PROTEST mock-stern expression gently shushing with one finger and book held close. Clear 1990s Japanese PC98 pixel clusters, expressive lineart, very close to reference. Real zero-alpha background. No outlines around silhouette except normal drawn dark contours, no labels, letters, floating marks, grids or scenery.
```

### 里斯本明信片

```text
Create a new wide landscape travel illustration (16:9 if possible), no lettering, no frame, no interface. The person in the reference is XiaoQing, a 20-year-old astronomy student. Match her exact purple bob with long side bangs, tiny ahoge, gathered low wavy side bun, blue eyes, single little dangling yellow star earring, adult anime proportions. Match the reference's fine, hand-pixelled anime adventure game art, clear silhouettes, warm shadows, controlled dither and charming face. FIRST TRAVEL POSTCARD: Miradouro de Santa Luzia in Lisbon, Portugal, in softly sunlit late afternoon in November. Clear blue Tagus in the middle distance beyond the rich terracotta roofs of Alfama; the balcony's blue-and-white azulejo panels and a little pergola in the foreground. A candid, 3/4 view of XiaoQing, medium-small on the left side of the composition, leaning her notebook on the railing, pencil in hand tracing the shapes of the roofs and glancing up toward the river. Cream cable-knit cardigan, navy collar and satchel. Fill the picture with a specific believable sense of place, the river and roofs also strong subjects. Room for her body and face, clean natural hands, no text or numbers in the image, no watermark.
```

### 共用约束与规格

各类图片的规格：

- 场景插画、首页和相册使用 16:9 构图。校园、奶茶、掌机、图书馆的静态图由空景和待机角色合成。
- 互动四格是 2×2 的透明图。
- 头像是 4×6、4×4 或 3×1 的栅格图。
- 旅行用的角色参考图是 2:3 的透明全身图。

#### 人设约束

场景插画、互动四格和头像都把这段放在最前面。

```text
New identity lock, applied before the historical scene brief. Reference 1 (new main illustration) and reference 2 (new head sheet) define XiaoQing, a 20-year-old university astronomy student in original anime proportions. Match their rounded cheek volume, SHORT rounded chin, small dot nose, dark strongly arched upper eyelashes, wide oval slate-blue and pale-blue eyes, short airy SMOKY GRAY-LAVENDER hair (#898193 neutral; light accents warm gray, never bright violet), parted uneven curved fringe with a triangular forehead gap, delicate SINGLE low curved ahoge, longer curved right cheek lock reaching collar, small low outward side-tied tuft directly behind HER RIGHT ear (viewer left in front or when her nose points toward image right); no second tuft. Warm peach skin with restrained cheek hatching. Small antique gold five-point drop with round stud at visible ear. In campus outfit use ivory pointed-collar cotton shirt, broad muted cocoa bow with two tails, loose matte SLATE BLUE (#52627C) knit cardigan with ribbing and low pockets, smoky blue-gray pleats and A5 dark navy hardbound BOOK with centered simple gilt Saturn, narrow gilt line and cloth tab. No spiral bindings. Keep particular outfits stipulated for dorm, gaming, library and travel. Expressiveness comes from eyebrows, eyelids, cheeks, and hands. Preserve the original face at game scale: soft not pointed, no glam lash flare, no carmine skin, no high antenna or candy-purple highlights. Pixel clusters and restrained dithering, not painted smooth shading, but do not deform the new facial identity.
```

#### 各类图片的要求

场景插画

```text
Reference 3 is the old release asset and the editing target for environment, lighting and camera only. Edit XiaoQing's appearance to match references 1 and 2 inside that exact visual novel frame: retain setting, key background objects, furniture and depth, moment, pose/camera, body placement, canvas ratio and empty negative space. Keep its 1990s PC-98 pixel clusters and clean silhouettes throughout; translate only the figure to the locked design. Output a single 16:9 full-bleed RGB game image.
```

互动四格

```text
Reference 3 is the old production pose sheet and is a layout/prop/pixel-style example only. Follow the named four poses, held objects and clothing from the historical brief. Match Reference 1 and 2 for face / short bob / exact right side tie / shape and depth of eye blue. Preserve the existing game atlas contract: square, exactly 2×2 equal cells, same character framing, same eye line and same head scale between standing/seated waist-up cells, one separate character in each quadrant, controlled alpha gutters around every piece. Upper left idle, upper right startled, bottom left sharing, bottom right playful protest. No generic sparkle or motion marks. For all normal waist-up actors center their heads and body, with each flat lower waist cutoff close to the bottom of its cell, hands inside, upper ahoge wholly inside cell. Truly transparent alpha background with clean pixel contour and no halos, remove all remnants of old background. Translucent phone / optical props can keep their drawn color and shape.
```

独立头像

```text
Reference 3 shows the layout only. Three equal-height head-and-shoulders portraits on genuine transparent background, perfectly equal cells in one 3:1 row, hair and shoulders inside each third. Front or a very slight three-quarter pointing viewer right, with visible right side tie on the viewer's left in every cell. Friendly, startled, then happy closed-eye grin. A 64 px dialogue portraits use case; recognizable as the same face and outfit from the new character model.
```

旅行参考全身图

```text
Use case: background-extraction. Reference 1 is the exact new non-chibi master. Make the same full-body figure available in the website's isolated travel identity reference; remove the surrounding paper and contact shadow only. Preserve facial features, original color and texture, complete thin curved ahoge, small right side-tied tuft, waving hand, shoes, and Saturn book. Preserve the exact pose, scale and design. Vertical 2:3 canvas, silhouette in full, real transparent alpha all around without halo or shadows, no fill or checkerboard.
```

里斯本明信片

```text
Reference 3 is the Lisbon postcard to redraw. Keep the faithful physical site, landscape composition, clothing, her lower-left placement and the Lisbon postcard moment. Make a small yellow boat clearly read on the Tagus as in the caption. Preserve tiled railing, cream cable knit, navy collar and satchel. Draw her sketching on the railing with the faint gold Saturn emblem on any visible dark blue book cover. PC-98 style, 16:9.
```

#### 夜间场景的局部修正

下面五段依次用于：睡眠四格的头部朝向、睡眠四格的呆毛、追番四格的头部朝向和侧扎发、睡眠场景插画、追番场景插画。两张场景插画都以对应四格图左上角的待机动作为参考。

```text
Use case: identity-preserve local character correction. Reference 1 is a production four-cell transparent pixel-art sprite sheet to edit. Reference 2 is the exact XiaoQing face and hair topology. Keep the RGB pixel-art outlines, blue quilts, white pillows, sleep and sit poses, four square quadrants, sizes and wholly transparent backgrounds. Edit only the orientation and construction of XiaoQing's heads. The person has just one low tied tuft: it must be on HER RIGHT, physically behind her right ear, so from near front it appears on the LEFT side of the image in each of the four cells. The released atlas accidentally shows the tuft on screen-right. Draw all four heads from three-quarter angle facing slightly towards image RIGHT (not left), with her visible right ear and matching tiny gold pendant and side tie on screen LEFT of her face. Preserve the right cheek lock down to the collar, crown gap with a delicate low curved ahoge, smooth rounded cheeks, small short chin, big dark-to-slate-blue eyes, muted gray lavender hair. The eye closures are distinct: upper left sleeping both eyes closed, upper right half hid under covers peeking with one eye, lower left relaxed and sleepy smiling, lower right upright yawning with open eyes. Preserve pillow on viewer left behind her head, shoulders and blue quilt. Give all four subjects genuinely transparent alpha with clean edges, keep each silhouette strictly in its square. No new background, no labels, no other elements.
```

```text
Use case: precise-object-edit. Reference 1 is the 2x2 transparent production sheet to edit. Reference 2 is XiaoQing's new technical head reference. Make a restricted edit to the four thin curved top ahoge strands ONLY: each originates on top of her head and arches toward her own right, on the left side of the viewer or diagonally toward upper-left as her head tilts. Rewrite just these four small strands, as delicate low arcs using the same dusty-gray lavender and PC98 pixels. Reduce the tall loop in the upright lower-right frame. Keep the existing restyled heads and cheeks, eyes, short side tie fixed just behind right ear on the viewer's LEFT of each head, ear and small star, expressions, collar, pillow and blue blankets, layout, silhouette, position and transparent alpha everywhere else. Keep all four subjects. No letters, backdrop or grid.
```

```text
Reference 1 is the square 2x2 PC-98 pixel-art production sheet to edit. Reference 2 shows the precise hairstyle and face convention. Correct the left/right identity of the four heads. Her one little gray-lavender side-tied tuft is attached at her own RIGHT behind her right ear. Across all four states draw the head almost front-facing or slightly turned toward viewer right (as in reference 2 front and right profiles), so the star-drop earring, short tied tuft and longer curved cheek lock appear at the LEFT side of the viewer, while the viewer-right side is an untied chin-length bob with ends turned under. Keep a low slim curved ahoge tipped toward viewer LEFT over her head. Enforce round cheeks, short rounded chin, blue oval irises and soft muted hair from reference 2. Mouth and eye poses preserve each state in reference 1. Keep the phone, white wired earbuds, cream button-up Saturn pajama collar, navy blanket, pixel texture, cool room/phone lighting and all existing state poses. The upper-left girl still watches her phone, upper-right lifts the earbud with a startled face, lower-left displays the horizontal phone screen and laughs, lower-right hugs the phone and gives a shush gesture. Keep hands and all hair completely within the correct cell. True transparent alpha surrounding every subject, exactly 2x2 equal tiles. No backdrop, lettering, grid, or other marks.
```

```text
Reference 1 is the original widescreen PC-98 dorm key art. Reference 2 is the final revised transparent sleeping sprite sheet. Reference 3 is the precise face and hairstyle. Keep the 16:9 scene, empty left side with moonlit window, telescope, desk, books and alarm clock, existing wooden dorm bed on right, patch of blue quilt and white pillow. Change the appearance of the sleeping student only, using the UPPER-LEFT sleeping pose in reference 2 for head and body silhouette. Her head gently tilts and turns toward viewer right, both eyes closed, round cheek and short jaw. One small side-tied gray-lavender tuft and a gold star just behind her OWN RIGHT ear, on viewer LEFT of her face. Thin low leftward arc atop the bob, right cheek lock by her collar. Pillow directly behind the head and both hands tucked by the quilt. Same natural soft blue evening light with PC-98 pixel clusters and dither. Keep the yellow notebook Saturn emblem on the table. Maintain all geometry and lighting of the original composition outside the figure. No text or frame.
```

```text
Reference 1 is the original widescreen PC-98 anime-watch dorm key art. Reference 2 is the final revised transparent sprite sheet. Reference 3 is the precise face and hairstyle. Keep the 16:9 moonlit four-person dorm and main character to the right, bunk rail, window, blanket, pillow, original color grading and camera framing. Change the appearance of the student only to use the UPPER-LEFT idle pose in reference 2. Bring her horizontal phone to naturally centered in front of her hands, screen faces her, eyes glance down at it, 3/4 face points slightly toward viewer right as in sprite reference. Head exactly her original soft rounded cheeks, blue oval eyes, small nose, grey-lavender bob, low slim curved leftward ahoge, visible gold star at her own right ear, little low tied tuft to viewer left behind that ear. Viewer-right bob ends at the jaw and does not have a tie. Keep cream Saturn pajama top, white wired earbuds, blue quilt, face glow from screen. Maintain pixel-cluster and dither rendering, original background untouched. No text or frame.
```
