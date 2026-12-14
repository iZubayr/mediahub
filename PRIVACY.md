# Maxfiylik va ma’lumotlarni saqlash

MediaHub foydalanuvchilar yuborgan Instagram havolalaridan shaxsiy yuklash
tarixi tuzmaydi. Admin foydalanuvchini kuzatuv ro‘yxatiga qo‘shishi, uning
havolalarini arxivlashi yoki tarixini ko‘rishi uchun funksiya yo‘q.

2026-10-26 dagi o‘zgarish ushbu eski funksiyani olib tashlaydi. Yangilanish
ishga tushganda `mediahub_download_history` va `mediahub_watched_users`
jadvallari ulardagi mavjud yozuvlar bilan birga o‘chiriladi. O‘chirilgan
arxivdan zaxira nusxa yoki yangi nusxa yaratilmaydi. Eski admin tugmalari
kuzatuvni qayta yoqa olmaydi. O‘zgarish foydalanuvchi maxfiyligini saqlash
va keraksiz ma’lumot yig‘ishni to‘xtatish uchun kiritilgan.

## Qaysi ma’lumotlar nima uchun ishlatiladi?

- **Yuklash va tiklash navbati:** so‘rov bajarilayotgan paytda havola,
  Telegram foydalanuvchi/chat/xabar identifikatorlari kerak bo‘ladi.
  Yakunlangan yuklash vazifasi navbatdan o‘chiriladi; bu shaxsiy tarix emas.
- **Webhook:** xabar bajarilguncha vaqtinchalik saqlanadi. Ishlov berilgach
  yoki uzilgan ish tiklashga belgilanganida to‘liq xabar payload’i tozalanadi.
  Takroriy yetkazishni aniqlash uchun update identifikatori/statusi ikki
  kunlik tozalash oynasida saqlanishi mumkin.
- **Texnik media keshi:** qayta yuklamaslik uchun havolaga tegishli Telegram
  fayl identifikatori va media metama’lumotlari saqlanishi mumkin. Unda
  foydalanuvchining yuklash tarixi yoki kuzatuv ro‘yxati yo‘q. Kesh muddati
  konfiguratsiyaga bog‘liq; muddati o‘tgan yozuvlar tozalashda olib tashlanadi.
- **Hisob va limitlar:** Telegram ID, ko‘rinadigan ism/username, faollik,
  bloklanganlik va limit hisoblagichlari statistika, spamdan himoya va
  admin yuboradigan umumiy xabarlar uchun saqlanadi. Havola arxivi bilan
  birlashtirilmaydi. «Hech qanday shaxsiy ma’lumot saqlanmaydi» degan da’vo
  qilinmaydi.
- **Diagnostika:** dastur havolalarni retry/fallback loglariga yozmaydi.
  Texnik xato turi, vaqt, job/update identifikatorlari kabi diagnostika
  yozuvlari qolishi mumkin.

Media olishda Instagram va sozlangan public media provayderlari, qo‘shiq
aniqlashda Shazam, to‘liq audio olishda YouTube, yuborishda Telegram qatnashadi.
Ularning ma’lumot saqlash tartibi MediaHub tomonidan boshqarilmaydi.

Rust versiyasida ochiq storis uchun standart so‘rov InSnoop’ga boradi va profil nomi unga yuboriladi. `STORY_ANONYMOUS_PROVIDER=instagram` tanlansa, so‘rov Instagram’ga boradi.
`STORY_ANONYMOUS_PROVIDER=storysaver` tanlansa, profil nomi StorySaver’ga
yuboriladi. `INSTAGRAM_AUDIO_RECOVERY_PROVIDER=instagramfix` yoqilsa,
ovozsiz nusxa qaytgan yakka ochiq videoning kodi Instagramfix’ga berilishi mumkin.
Storis va cheklangan post uchun admin sessiyalari alohida yoqiladi. Cookie
qiymatlari faqat Instagram’ga beriladi. Sessiya orqali ochilgan media manzili
va Telegram fayl ID’si umumiy keshga yozilmaydi. Audio aniqlash tugmasi
bosilganda Shazam’ga ovozning raqamli izi, to‘liq qo‘shiq qidirilganda
YouTube’ga nom va ijrochi beriladi.

Joriy bazadan arxivni o‘chirish avval yuborilgan Telegram xabarlarini,
oldingi eksportlarni, tarixiy server loglarini yoki hosting provayderining
avtomatik zaxira nusxalarini avtomatik ravishda o‘chirmaydi. Operator eski
nusxalarning alohida saqlash/tozalash tartibini ham boshqarishi kerak.
