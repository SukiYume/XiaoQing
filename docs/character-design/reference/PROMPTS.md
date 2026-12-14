# 小青生成提示词

这里收录小青各类图片交给 GPT Image 的提示词：项目首页立绘、设定图册各页，以及小青观测站网页里的场景图、头像和互动四格图。形象设定见[角色设定集](README.md)。

## 项目首页立绘

[小青全身立绘](../../assets/xiaoqing-full-body.png)用于项目首页，竖版、透明背景。图像输入是小青的头像《小青.png》，也就是提示词里的 `Input image 1`。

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

## 观测站网页场景图

观测站的图片都用 PC-98 像素风。每张图的提示词由三段拼成：先写[人设约束](#人设约束)，再写[这类图片的要求](#各类图片的要求)，最后写下面对应场景的提示词。场景提示词决定地点、光线、服装、手持道具和动作。图像输入依次为[非 Q 版主立绘](standard/01-key-visual.webp)、[头部设定](standard/04-head-details.webp)和这张图的构图底图。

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
