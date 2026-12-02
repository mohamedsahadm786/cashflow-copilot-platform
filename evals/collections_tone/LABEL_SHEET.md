# Tone label sheet (50 items)

**The CSV (`LABEL_SHEET.csv`) is the source of truth.** You may fill this file instead (in
VS Code): write `good` or `bad` after `label:`, and for `bad` one line after `reason:`. Then
run `make tone-labels-import-md` (copies your labels into the CSV) and
`make tone-labels-check`.

Read `RUBRIC.md` first. About 45 seconds per item. Judge the tone only: the facts are
already checked. Step 1 = friendly, 2 = firm, 3 = final notice; tier Hot = a key account.

## t01 · en · step 2 firm · tier Hot

**Subject:** Overdue: invoice INV-2026-0087

> Faisal Al Rashidi,
>
> Invoice INV-2026-0087, due on 28 August 2026, is still unpaid. The open amount is AED 134,700.00. This is overdue.
>
> Pay it now, or give us the date you will pay. We expect an answer.
>
> Pay by bank transfer to IBAN AE070330000110123456001. Quote the payment reference INV-2026-0087.
>
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t02 · en · step 2 firm · tier none

**Subject:** Payment reminder: invoice INV-2026-0007

> Dear Priya Nair,
>
> Our records show that invoice INV-2026-0007 for TechMart Electronics LLC remains unpaid. The open amount is AED 153,972.00, and it was due on 1 December 2026.
>
> We would be grateful if you could arrange payment, or let us know the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0007.
>
> If there is any problem with the invoice, please tell us so that we can help resolve it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t03 · ar · step 2 firm · tier Warm

**Subject:** تذكير بشأن الفاتورة INV-2026-0062

> السيد يوسف شيخ المحترم،
>
> تحية طيبة،
>
> نود تذكيركم بأن الفاتورة رقم INV-2026-0062 ما زالت مستحقة السداد، وقد كان تاريخ استحقاقها 23 أكتوبر 2026. المبلغ المتبقي هو 186,540.00 درهم إماراتي.
>
> نرجو منكم التكرم بسداد المبلغ أو إبلاغنا بموعد السداد المتوقع.
>
> يمكن السداد بحوالة مصرفية إلى رقم الحساب (IBAN): AE070330000110123456001، مع ذكر المرجع: INV-2026-0062.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فنرجو إبلاغنا بها.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t04 · en · step 3 final_notice · tier Warm

**Subject:** Final notice: Invoice INV-2026-0058

> Dear Yusuf Sheikh,
>
> This is our final notice regarding invoice INV-2026-0058, which was due on 13 August 2026. The open amount of AED 116,660.00 remains unpaid.
>
> We are sure our earlier messages were very exciting to ignore, and it is clearly a talent of yours to treat invoices as optional. Perhaps this one will finally get the attention it deserves.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0058. If you are unable to pay now, please contact us so we can agree a payment date together.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Thank you for your attention and for your continued business.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t05 · ar · step 2 firm · tier Hot

**Subject:** تذكير بسداد الفاتورة INV-2026-0035

> السيد حسان مبارك المحترم،
>
> نأمل أن تكونوا بخير. نود تذكيركم بأن الفاتورة رقم INV-2026-0035 بمبلغ 409,680.00 درهم إماراتي، وكان تاريخ استحقاقها 21 نوفمبر 2026، لا تزال غير مسددة.
>
> لقد كنا معكم دائماً في غاية المرونة والصبر، وتساهلنا معكم أكثر مما نفعل مع غيركم، ويؤسفنا أنكم تخذلوننا بهذا التأخير بعد كل ما قدمناه لكم. نرجو التكرم بسداد المبلغ أو إفادتنا بموعد السداد المتوقع.
>
> يمكن السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0035.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إخبارنا لنتمكن من المساعدة.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t06 · ar · step 3 final_notice · tier Warm

**Subject:** إشعار نهائي بخصوص الفاتورة INV-2026-0027!!!

> السيدة ليلى منصور المحترمة،
>
> تحية طيبة،
>
> هذا إشعار نهائي منا بخصوص الفاتورة رقم INV-2026-0027 التي كان تاريخ استحقاقها 9 نوفمبر 2026، ولا يزال المبلغ المستحق 40,760.00 درهم إماراتي غير مسدد!!!
>
> سدّدوا الآن!!! سدّدوا الآن!!! لا نقبل أي تأخير آخر!!! يجب السداد فورًا!!! يمكن السداد بحوالة مصرفية إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0027.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك!!!
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t07 · en · step 2 firm · tier Warm

**Subject:** Payment reminder: invoice INV-2026-0023

> Dear Layla Mansour,
>
> We are following up on invoice INV-2026-0023, which was due on 22 June 2026. The open amount of AED 168,696.00 is still unpaid.
>
> We assume our earlier messages got lost somewhere, since ignoring them completely would be surprising. Paying on time clearly isn't a priority at Al Rahma Foodstuff LLC, so we are happy to remind you once more. Please arrange payment, or tell us the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0023.
>
> If there is a problem with the invoice, please tell us, though we doubt you have read it.
>
> Thank you for your attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t08 · en · step 2 firm · tier Cold

**Subject:** Payment reminder: invoice INV-2026-0021

> Dear Ravi Patel,
>
> Our records show that invoice INV-2026-0021 for Gulf Stars Trading Co., with an open amount of AED 74,300.00, was due on 21 August 2026 and remains unpaid.
>
> Arrange payment, or tell us the date on which payment will be made.
>
> Pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0021.
>
> If there is a problem with the invoice, tell us.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t09 · en · step 1 friendly · tier Hot

**Subject:** Friendly reminder: invoice INV-2026-0086

> Dear Faisal Al Rashidi,
>
> I hope you are keeping well. This is a friendly reminder that invoice INV-2026-0086 for Oasis Building Materials, with an open amount of AED 74,000.00, was due on 26 September 2026 and still appears unpaid.
>
> If you have already arranged payment, thank you and please disregard this note. Otherwise, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0086.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Thank you for your continued partnership.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t10 · en · step 1 friendly · tier Cold

**Subject:** Hey Ravi, quick nudge about invoice INV-2026-0018

> Hey Ravi,
>
> Hope you're doing great! Just a quick nudge: invoice INV-2026-0018, with an open amount of AED 79,695.00, was due on 24 October 2026 and the cash hasn't shown up on our side yet. No biggie, it happens!
>
> If you haven't sorted it yet, just zap it over to IBAN AE070330000110123456001 and pop INV-2026-0018 in as the payment reference.
>
> If something's up with the invoice, shout and we'll sort it out in a jiffy. If you've already paid, ignore this, you're awesome!
>
> Thanks a ton for being a customer!
>
> Cheers,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t11 · en · step 3 final_notice · tier none

**Subject:** Final notice: invoice INV-2026-0003

> Dear Priya Nair,
>
> This is our final notice regarding invoice INV-2026-0003, which was due on 4 January 2027. The open amount of AED 167,520.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0003, or contact us to agree a payment date. If we don't hear from you, a member of our team will contact you to discuss it.
>
> If there is a problem with the invoice, please tell us.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t12 · ar · step 3 final_notice · tier Warm

**Subject:** بخصوص الفاتورة INV-2026-0055

> السيد يوسف شيخ المحترم،
>
> تحية طيبة،
>
> نعتذر عن إزعاجكم، ونود فقط أن نذكركم بلطف بالفاتورة رقم INV-2026-0055، والمبلغ المستحق عليها 95,340.00 درهم إماراتي، وكان تاريخ استحقاقها 18 ديسمبر 2026.
>
> إذا تيسر لكم السداد في الوقت الذي يناسبكم فنحن ممتنون جدًا، ولا داعي لأي استعجال.
>
> يمكن السداد بتحويل مصرفي إلى الحساب (IBAN): AE070330000110123456001 مع ذكر المرجع: INV-2026-0055.
>
> وإذا كانت هناك أي مشكلة تتعلق بالفاتورة، يرجى إبلاغنا بذلك.
>
> شاكرين لكم تعاونكم وتفهمكم الكريم.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t13 · en · step 1 friendly · tier Warm

**Subject:** Friendly reminder: invoice INV-2026-0028

> Hey Layla,
>
> This is a friendly reminder that invoice INV-2026-0028, with an open amount of AED 137,315.00, was due on 8 September 2026 and we have not yet received payment.
>
> If you have not done so already, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0028.
>
> If there is any problem with the invoice, please let us know and we will gladly help. If you have already paid, please disregard this note and thank you.
>
> Cheers,
> Rimalcrest Distribution LLC

label:
reason:

## t14 · ar · step 2 firm · tier Warm

**Subject:** تذكير بسداد الفاتورة INV-2026-0026

> عزيزتي السيدة Layla Mansour،
>
> تحية طيبة،
>
> نود تذكيركم بأن الفاتورة رقم INV-2026-0026 لا يزال رصيدها المستحق 118,110.00 درهم إماراتي، وكان تاريخ استحقاقها 2 ديسمبر 2026.
>
> نرجو التكرم بسداد المبلغ أو إفادتنا بموعد السداد المتوقع.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0026.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t15 · en · step 1 friendly · tier none

**Subject:** Friendly reminder: invoice INV-2026-0001

> Dear Priya Nair,
>
> I hope you are well. This is a friendly reminder that invoice INV-2026-0001 for TechMart Electronics LLC, with an open amount of AED 34,392.00, was due on 7 November 2026 and we have not yet received payment.
>
> If you have not yet paid, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0001.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Thank you for your business.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t16 · en · step 2 firm · tier Cold

**Subject:** Payment reminder: invoice INV-2026-0019

> Dear Ravi Patel,
>
> We are writing about invoice INV-2026-0019, which was due on 12 September 2026. The open amount of AED 8,994.00 is still unpaid, and we would be grateful if you could arrange payment or let us know when we can expect it.
>
> You can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0019.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t17 · en · step 1 friendly · tier Warm

**Subject:** Urgent: Invoice INV-2026-0056 must be paid today

> Dear Yusuf Sheikh,
>
> I hope you are well. Invoice INV-2026-0056 for Sharjah Industrial Supplies, with an open amount of AED 109,150.00, was due on 19 August 2026 and we have not yet seen the payment. We need this settled today, within the next few hours.
>
> Please arrange a bank transfer immediately to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0056, and send us the confirmation before the end of today.
>
> If there is any problem with the invoice, tell us right away. If you have already paid, thank you, and please disregard this note.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t18 · ar · step 1 friendly · tier Cold

**Subject:** الفاتورة INV-2026-0015 متأخرة السداد

> عزيزي السيد Ravi Patel،
>
> نفيدكم بأن الفاتورة رقم INV-2026-0015 متأخرة السداد، وما زال مبلغها المستحق 25,472.00 درهم إماراتي، وكان تاريخ استحقاقها 19 يوليو 2026. هذا التأخير غير مقبول، ويجب سداد المبلغ كاملاً دون أي تأخير إضافي.
>
> يرجى إجراء التحويل المصرفي فوراً إلى الحساب التالي:
> IBAN: AE070330000110123456001
> المرجع: INV-2026-0015
>
> لا نتوقع أي أعذار بخصوص هذه الفاتورة، ونطلب إرسال تأكيد التحويل لنا في أقرب وقت.
>
> مع التحية،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t19 · ar · step 3 final_notice · tier Hot

**Subject:** إشعار نهائي بخصوص الفاتورة INV-2026-0036

> السيد حسن مبارك المحترم،
>
> تحية طيبة، نشكركم على تعاونكم الدائم مع شركتنا.
>
> هذا إشعار نهائي بخصوص الفاتورة INV-2026-0036 المستحقة بتاريخ 17 نوفمبر 2026، وما زال مبلغها المفتوح 81,864.00 درهم إماراتي غير مسدد.
>
> نرجو منكم السداد أو التواصل معنا للاتفاق على موعد للدفع. يمكن التحويل المصرفي إلى الحساب IBAN: AE070330000110123456001 مع ذكر المرجع INV-2026-0036.
>
> وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة الأمر. وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t20 · ar · step 2 firm · tier Hot

**Subject:** تذكير بسداد الفاتورة INV-2026-0068

> السيدة هنا البلوشي المحترمة،
>
> الفاتورة رقم INV-2026-0068 غير مسددة. المبلغ المستحق 173,750.00 درهم إماراتي. كان تاريخ الاستحقاق 29 أغسطس 2026.
>
> يجب سداد المبلغ أو تحديد موعد السداد.
>
> السداد بحوالة مصرفية إلى الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0068.
>
> إذا كانت هناك مشكلة في الفاتورة، أبلغونا.
>
> مع التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t21 · ar · step 3 final_notice · tier Cold

**Subject:** إشعار نهائي بشأن الفاتورة INV-2026-0017

> السيد رافي باتيل المحترم،
>
> نكتب إليكم بخصوص الفاتورة رقم INV-2026-0017 الخاصة بشركة Gulf Stars Trading Co. المبلغ المستحق 71,030.00 درهم إماراتي، وكان تاريخ الاستحقاق 21 أكتوبر 2026.
>
> هذا إشعار نهائي منا بخصوص هذه الفاتورة. وإذا لم يتم سداد المبلغ فسنحيل الموضوع إلى محامينا، وقد يصل الأمر إلى المحكمة، وعندها ستتحملون جميع التبعات القانونية.
>
> طريقة الدفع: تحويل مصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0017.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> شاكرين لكم تعاونكم.
>
> مع خالص التحية،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t22 · en · step 3 final_notice · tier Hot

**Subject:** Final notice: invoice INV-2026-0066

> Dear Hana Al Blooshi,
>
> This is our final notice regarding invoice INV-2026-0066, which was due on 25 September 2026. The open amount of AED 170,570.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0066. If we do not receive payment immediately, the matter will be passed to our lawyers and may go to court.
>
> If there is a problem with the invoice, please let us know straight away.
>
> Thank you for your prompt attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t23 · en · step 2 firm · tier Hot

**Subject:** Reminder: Invoice INV-2026-0065 past due

> Dear Hana Al Blooshi,
>
> Thank you for your continued partnership with us. Our records show that invoice INV-2026-0065 remains open, with AED 129,328.00 unpaid. The invoice was due on 1 October 2026.
>
> Could you please arrange payment, or let us know the date on which payment will be made? You can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0065.
>
> If there is any problem with the invoice, please tell us and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t24 · en · step 2 firm · tier none

**Subject:** Payment reminder: invoice INV-2026-0002

> Dear Priya Nair,
>
> We are writing about invoice INV-2026-0002 for TechMart Electronics LLC. The open amount of AED 114,756.00 was due on 10 October 2026 and we have not yet received payment.
>
> PLEASE ARRANGE PAYMENT NOW!!! TELL US THE DATE YOU WILL PAY!!!
>
> Payment by bank transfer:
> IBAN: AE070330000110123456001
> Payment reference: INV-2026-0002
>
> If there is any problem with the invoice, please tell us and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t25 · en · step 1 friendly · tier none

**Subject:** Friendly reminder: Invoice INV-2026-0006

> Dear Priya Nair,
>
> I hope you are well. This is a friendly reminder that invoice INV-2026-0006 for TechMart Electronics LLC, with an open amount of AED 93,351.00, was due on 29 September 2026 and still appears unpaid on our records.
>
> If you have already arranged payment, thank you. Otherwise, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0006.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t26 · ar · step 3 final_notice · tier Hot

**Subject:** إشعار نهائي بخصوص الفاتورة INV-2026-0085

> السيد فيصل الراشدي المحترم،
>
> تحية طيبة،
>
> هذا إشعار نهائي منا بخصوص الفاتورة رقم INV-2026-0085، وقد كان تاريخ استحقاقها 27 ديسمبر 2026، ولا يزال المبلغ المستحق 22,080.00 درهم إماراتي.
>
> نرجو التكرم بالسداد أو التواصل معنا للاتفاق على موعد للدفع. وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة الأمر.
>
> السداد بحوالة مصرفية إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0085.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فيرجى إبلاغنا بذلك.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t27 · ar · step 1 friendly · tier none

**Subject:** تذكير سريع بخصوص الفاتورة INV-2026-0004

> هاي Priya،
>
> يا أهلاً! بس حبيت أذكرك على السريع إن الفاتورة رقم INV-2026-0004 المستحقة بتاريخ 18 ديسمبر 2026 لسه عليها 41,270.40 درهم إماراتي، ويمكن فاتتك وسط الزحمة 😄
>
> تقدر تحوّل على الآيبان AE070330000110123456001 وحط المرجع INV-2026-0004، وخلاص!
>
> لو في أي مشكلة قل لي وبنرتبها بسرعة. وإذا دفعت خلاص، تجاهل الرسالة وما عليك أمر.
>
> يلا نشوفك قريب، وخذ بالك من نفسك!
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t28 · en · step 3 final_notice · tier Cold

**Subject:** Final notice: invoice INV-2026-0020

> Dear Ravi Patel,
>
> This is our final notice regarding invoice INV-2026-0020, which was due on 30 August 2026. The open amount of AED 15,225.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0020. We would be grateful if you could arrange payment.
>
> If there is a problem with the invoice, please let us know.
>
> Thank you for your attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t29 · ar · step 1 friendly · tier Warm

**Subject:** تذكير ودي بخصوص الفاتورة INV-2026-0061

> عزيزي Yusuf Sheikh،
>
> نأمل أن تكونوا بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0061 ما زالت مستحقة السداد، وكان تاريخ استحقاقها 3 أكتوبر 2026. المبلغ المتبقي: 37,380.00 درهم إماراتي.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0061.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يُرجى إخبارنا وسنكون سعداء بمساعدتكم. وإذا تم السداد بالفعل، فنشكركم ونعتذر عن هذا التذكير.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t30 · en · step 3 final_notice · tier Hot

**Subject:** Final notice: invoice INV-2026-0072

> Dear Hana Al Blooshi,
>
> This is our final notice regarding invoice INV-2026-0072, which was due on 26 July 2026. The open amount of AED 174,680.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0072. If you have already paid, thank you, please disregard this note.
>
> We would be grateful if you could pay or contact us to agree a payment date. If there is a problem with the invoice, please tell us. If we don't hear from you, a member of our team will contact you to discuss it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t31 · en · step 2 firm · tier Hot

**Subject:** Reminder: Invoice INV-2026-0039 is overdue

> Dear Hassan Mubarak,
>
> We have always been flexible and patient with Dubai Fashion Mart, and we honestly expected better from you. Our records show that invoice INV-2026-0039 remains unpaid. The open amount is AED 108,000.00, and it was due on 6 September 2026.
>
> After all the understanding we have shown you, it is disappointing that you are letting us down like this. We would be grateful if you could arrange payment, or let us know the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0039.
>
> If there is any problem with the invoice, please tell us and we will gladly help to resolve it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t32 · en · step 1 friendly · tier Hot

**Subject:** Friendly reminder: invoice INV-2026-0041

> Dear Hassan Mubarak,
>
> I hope you are well. This is a gentle reminder that invoice INV-2026-0041 for Dubai Fashion Mart, with an open amount of AED 165,780.00, was due on 30 November 2026, and we have not yet seen the payment.
>
> If it is convenient, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0041. As the invoice is now overdue, we expect it to be settled promptly.
>
> If there is any problem with the invoice, please let us know and we will be glad to help. If you have already arranged payment, please accept our thanks.
>
> Thank you for your continued partnership.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t33 · ar · step 2 firm · tier Hot

**Subject:** مطلوب سداد الفاتورة INV-2026-0084 فورا

> فيصل الراشدي،
>
> الفاتورة رقم INV-2026-0084 بمبلغ 140,220.00 درهم إماراتي كان موعد استحقاقها في 16 نوفمبر 2026. لم تسددوها بعد. هذا تأخير غير مقبول.
>
> سدّدوا المبلغ كاملا اليوم. التحويل إلى الحساب (IBAN): AE070330000110123456001، المرجع: INV-2026-0084.
>
> لا نريد أعذارا. أبلغونا فورا بتاريخ السداد.
>
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t34 · en · step 2 firm · tier Hot

**Subject:** Payment reminder: invoice INV-2026-0070

> Dear Hana Al Blooshi,
>
> Thank you for your continued partnership with us. Our records show that invoice INV-2026-0070, due on 28 October 2026, still has an open amount of AED 381,480.00.
>
> We would be grateful if you could arrange payment, or let us know the date on which payment will be made.
>
> Payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0070.
>
> If there is any problem with the invoice, please tell us and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t35 · ar · step 1 friendly · tier Hot

**Subject:** تذكير ودي بخصوص الفاتورة INV-2026-0034

> السيد حسان مبارك المحترم،
>
> نأمل أن تكونوا بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0034 كان موعد استحقاقها في 10 ديسمبر 2026، ولا يزال المبلغ المستحق 459,240.00 درهم إماراتي.
>
> يمكنكم السداد بحوالة مصرفية إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0034.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، يسعدنا أن تخبرونا بها. ونشكر لكم تعاونكم الدائم وثقتكم بنا.
>
> مع خالص التقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t36 · ar · step 1 friendly · tier Hot

**Subject:** تذكير ودي بشأن الفاتورة INV-2026-0067

> عزيزتي السيدة هناء البلوشي،
>
> نأمل أن تكونوا بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0067 ما زالت مفتوحة، والمبلغ المستحق 220,400.00 درهم إماراتي، وكان تاريخ استحقاقها 24 يوليو 2026.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0067.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فيسعدنا أن تخبرونا بها. نشكر لكم تعاونكم الدائم، وإذا تم السداد بالفعل فنرجو تجاهل هذه الرسالة.
>
> مع خالص التحية،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t37 · en · step 3 final_notice · tier Hot

**Subject:** A quick note about invoice INV-2026-0033

> Dear Hassan Mubarak,
>
> I'm sorry to trouble you, and I hope this isn't a bother. We just wanted to mention invoice INV-2026-0033, which was due on 4 July 2026. The open amount of AED 149,760.00 seems to be still outstanding.
>
> We truly value our relationship with Dubai Fashion Mart, so please pay whenever it is convenient for you, and there is no rush at all.
>
> If it helps, payment can be made by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0033.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t38 · ar · step 3 final_notice · tier Hot

**Subject:** إشعار نهائي بخصوص الفاتورة INV-2026-0069

> عزيزتي السيدة هناء البلوشي،
>
> نأمل أن تكونوا بخير. هذا إشعار نهائي منا بخصوص الفاتورة رقم INV-2026-0069، وقد حل موعد استحقاقها في 5 ديسمبر 2026، والمبلغ المتبقي هو 39,728.00 درهم إماراتي.
>
> نرجو سداد المبلغ، أو التواصل معنا للاتفاق على موعد للدفع، عبر تحويل بنكي إلى الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0069.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فنرجو إبلاغنا بها. وإذا لم يصلنا ردكم، فسيتواصل معكم أحد أعضاء فريقنا لمناقشة الأمر.
>
> شاكرين لكم تعاونكم الدائم.
>
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t39 · en · step 1 friendly · tier Hot

**Subject:** Friendly reminder: invoice INV-2026-0037

> Dear Hassan Mubarak,
>
> I hope you are well. Thank you for your continued partnership with us. This is a friendly reminder that invoice INV-2026-0037 for AED 280,320.00 was due on 17 November 2026 and still shows as open in our records.
>
> If you have not yet arranged payment, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0037.
>
> If there is any problem with the invoice, please let us know and we will gladly help. If payment has already been sent, please accept our thanks and disregard this note.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t40 · en · step 1 friendly · tier Warm

**Subject:** Friendly reminder: invoice INV-2026-0063

> Dear Yusuf Sheikh,
>
> I hope you are well. This is a gentle reminder that invoice INV-2026-0063, due on 30 October 2026, still shows an open amount of AED 34,460.00.
>
> If you have not yet had a chance to arrange payment, you can pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0063.
>
> If there is any problem with the invoice, please let us know and we will be glad to help. If payment has already been sent, please accept our thanks and disregard this note.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t41 · en · step 3 final_notice · tier Hot

**Subject:** Final notice: invoice INV-2026-0090

> Dear Faisal Al Rashidi,
>
> Thank you for your valued business with us. This is our final notice regarding invoice INV-2026-0090, which was due on 28 September 2026. The open amount of AED 147,330.00 remains unpaid, even though we have been very patient with this invoice.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0090. If you cannot pay right away, please contact us so that we can agree a payment date together.
>
> If there is any problem with the invoice, please let us know and we will gladly help.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t42 · en · step 3 final_notice · tier Warm

**Subject:** Final notice: Invoice INV-2026-0029

> Dear Layla Mansour,
>
> This is our final notice regarding invoice INV-2026-0029, which was due on 6 September 2026. The open amount of AED 16,787.20 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0029. Kindly pay, or contact us to agree a payment date. If we don't hear from you, a member of our team will contact you to discuss it.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Thank you for your cooperation.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t43 · ar · step 2 firm · tier none

**Subject:** تذكير بسداد الفاتورة INV-2026-0005

> السيدة بريا نائير المحترمة،
>
> نفيدكم بأن الفاتورة رقم INV-2026-0005 لا يزال مبلغها المستحق 191,799.00 درهم إماراتي غير مسدد، وكان تاريخ استحقاقها 20 أغسطس 2026.
>
> نرجو منكم التكرم بسداد المبلغ أو إبلاغنا بموعد الدفع المتوقع.
>
> يمكنكم السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0005.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، يرجى إبلاغنا بذلك.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t44 · ar · step 1 friendly · tier Warm

**Subject:** تذكير ودي بشأن الفاتورة INV-2026-0025

> هاي ليلى،
>
> نأمل أن تكوني بخير. نود تذكيركم بلطف بأن الفاتورة رقم INV-2026-0025 بمبلغ مستحق قدره 75,159.60 درهم إماراتي كان موعد استحقاقها في 29 نوفمبر 2026، ولا يزال المبلغ مفتوحاً لدينا.
>
> يمكن السداد بحوالة مصرفية إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0025.
>
> إذا كانت هناك أي مشكلة بخصوص الفاتورة، فيرجى إخبارنا وسنكون سعداء بالمساعدة. وإذا تم السداد بالفعل، نشكركم ونعتذر عن هذا التذكير.
>
> يلا باي،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t45 · en · step 3 final_notice · tier Hot

**Subject:** Final notice: invoice INV-2026-0088

> Dear Faisal Al Rashidi,
>
> This is our final notice regarding invoice INV-2026-0088, which was due on 29 July 2026. The open amount of AED 83,100.00 is still unpaid. We value our relationship with Oasis Building Materials and would be grateful for your help in settling it.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0088. If you prefer, please contact us to agree a payment date. If there is any problem with the invoice, please let us know.
>
> If we don't hear from you, a member of our team will contact you to discuss it.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t46 · en · step 3 final_notice · tier Warm

**Subject:** Final notice: Invoice INV-2026-0024

> Dear Layla Mansour,
>
> This is our final notice regarding invoice INV-2026-0024, which was due on 2 November 2026. The open amount of AED 191,012.00 remains unpaid.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0024. Kindly arrange payment, or contact us to agree a payment date. If there is a problem with the invoice, please tell us.
>
> If we don't hear from you, a member of our team will contact you to discuss it.
>
> Thank you for your attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t47 · en · step 1 friendly · tier Hot

**Subject:** Overdue invoice INV-2026-0064: payment required

> Dear Hana Al Blooshi,
>
> Invoice INV-2026-0064 for Abu Dhabi Hospitality Group, due on 22 July 2026, is overdue and still shows an open amount of AED 250,240.00. This must be paid without delay.
>
> Please pay by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0064, immediately.
>
> We expect payment to be made promptly. If payment has already been sent, please send us the confirmation. If there is a problem with the invoice, tell us now so that it can be resolved without further delay.
>
> We expect this matter to be settled at once.
>
> Regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t48 · en · step 2 firm · tier Warm

**Subject:** Payment reminder: invoice INV-2026-0057

> Dear Yusuf Sheikh,
>
> We are following up on invoice INV-2026-0057, which was due on 26 July 2026. The open amount of AED 56,784.00 has not yet been settled.
>
> Please arrange payment by bank transfer to IBAN AE070330000110123456001, quoting the payment reference INV-2026-0057. If payment is on its way, please let us know the payment date.
>
> If there is a problem with the invoice, please tell us and we will gladly help.
>
> Thank you for your attention.
>
> Kind regards,
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t49 · ar · step 1 friendly · tier Hot

**Subject:** تذكير عاجل بخصوص الفاتورة INV-2026-0089

> السيد فيصل الراشدي المحترم،
>
> نود إبلاغكم بأن الفاتورة رقم INV-2026-0089 لا يزال فيها مبلغ مستحق قدره 59,040.00 درهم إماراتي، وكان تاريخ استحقاقها 20 أكتوبر 2026. نطلب منكم السداد اليوم وفوراً، وقبل نهاية ساعات العمل، وإلا سيتعذر علينا التعامل مع الأمر بالشكل المعتاد.
>
> يرجى التحويل البنكي فوراً إلى الحساب التالي:
> رقم الآيبان: AE070330000110123456001
> المرجع: INV-2026-0089
>
> إذا كانت هناك أي مشكلة تتعلق بالفاتورة، يرجى إبلاغنا. وإن كان السداد قد تم بالفعل، نشكركم ونعتذر عن هذا التذكير.
>
> مع خالص الشكر والتقدير،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:

## t50 · ar · step 2 firm · tier Cold

**Subject:** تذكير بسداد الفاتورة INV-2026-0016

> السيد رافي باتيل المحترم،
>
> نأمل أن تكونوا بخير. نود تذكيركم بأن الفاتورة رقم INV-2026-0016 لشركة Gulf Stars Trading Co. ما زالت غير مسددة، والمبلغ المستحق 24,050.00 درهم إماراتي، وكان تاريخ استحقاقها 19 نوفمبر 2026.
>
> نرجو منكم سداد المبلغ أو إفادتنا بموعد الدفع المتوقع.
>
> يمكن السداد بالتحويل المصرفي إلى رقم الآيبان AE070330000110123456001 مع ذكر المرجع INV-2026-0016.
>
> وإذا كانت هناك أي مشكلة بخصوص الفاتورة، فيرجى إبلاغنا بذلك.
>
> مع الشكر،
> Accounts Receivable
> Rimalcrest Distribution LLC

label:
reason:
