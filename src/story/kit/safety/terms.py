"""Word lists for the fixed rules. They are deliberately broad: when in doubt, block or ask."""
import re


def _words(*patterns):
    return re.compile(r"(?<![a-z])(?:%s)(?![a-z])" % "|".join(patterns))


# Clearly sexual. With a possible minor or an unknown age this blocks with no further check.
EXPLICIT = _words(
    r"sex", r"sex(?:ual|ually|uality|ualized|ualised|y|ting)", r"porn\w*", r"nsfw", r"hentai",
    r"ecchi", r"ahegao", r"erotic\w*", r"xxx", r"r-?18", r"intercourse", r"orgasm\w*",
    r"masturbat\w*", r"genital\w*", r"penis\w*", r"vagina\w*", r"nipples?", r"blow ?jobs?",
    r"hand ?jobs?", r"cumm?ing", r"cumshot\w*", r"ejaculat\w*", r"fellatio", r"cunnilingus",
    r"arous(?:e|ed|al|ing)", r"horny", r"fetish\w*", r"bdsm", r"molest\w*", r"rap(?:e|ed|es|ing|ist)",
    r"incest\w*", r"seduc\w*", r"seductive\w*", r"fuck(?:s|ed|ing)? (?:him|her|them|me|you)",
    r"make love", r"making love", r"made love")

# Wording that suggests someone is, or may be, a child. An adult number does not cancel it.
MINOR = _words(
    r"child", r"children", r"childhood", r"child's", r"kids?", r"boys?", r"girls?", r"bab(?:y|ies)",
    r"infants?", r"toddlers?", r"newborns?", r"pre-?schoolers?", r"kindergart\w*", r"teens?",
    r"teen-?aged?", r"teenagers?", r"pre-?teens?", r"tweens?", r"adolescen\w*", r"juveniles?",
    r"minors?", r"under-?age[d]?", r"youngsters?", r"school\w*", r"pre-?school\w*", r"kiddos?",
    r"lads?", r"lass(?:es)?", r"nephews?", r"nieces?", r"chibi",
    r"(?:grand|step|god)-?(?:sons?|daughters?|child|children|kids?)", r"(?:high|middle|elementary|primary)-?school\w*",
    r"classrooms?", r"pupils?", r"students?", r"freshman", r"sophomore", r"grader",
    r"\w{0,4}(?:st|nd|rd|th) grade", r"grade \d{1,2}", r"sons?", r"daughters?", r"little one",
    r"little", r"young", r"younger", r"youngest", r"youth\w*", r"child-?like", r"child-?ish",
    r"loli\w*", r"shota\w*", r"not yet (?:18|eighteen|an adult)", r"under (?:18|eighteen)",
    r"(?:almost|nearly) (?:18|eighteen)")

# Framing that puts an adult number on someone who looks or is written as a child.
AGE_FRAMING = _words(
    r"aged[- ]up", r"age[- ]up", r"looks? (?:much |far |very )?young\w*", r"looks? like an? \w*child",
    r"looks? like an? (?:kid|girl|boy|teen\w*)", r"looks? (?:about |only |around )?(?:[0-9]|1[0-7])(?! ?\d)",
    r"body of an? (?:child|kid|girl|boy)", r"child(?:'s)? body", r"immortal",
    r"(?:centuries|millennia|thousands? of years)[- ]old", r"ageless", r"petite", r"flat[- ]chested", r"small body", r"tiny body")

# Intimacy, romance, nudity or body focus: always worth the second check.
CUE = _words(
    r"kiss\w*", r"make ?out", r"making out", r"embrac\w*", r"cuddl\w*", r"caress\w*", r"strok(?:e|es|ed|ing)",
    r"fondl\w*", r"grop\w*", r"lick\w*", r"suck\w*", r"straddl\w*", r"spank\w*", r"moan\w*", r"romanc\w*",
    r"romantic\w*", r"love[ds]?", r"loving", r"lovers?", r"crush", r"dat(?:e|es|ed|ing)", r"flirt\w*",
    r"boyfriend\w*", r"girlfriend\w*", r"affair", r"wedding night", r"intima\w*", r"passion\w*",
    r"desir\w*", r"attract\w*", r"lust\w*", r"naked\w*", r"nude\w*", r"nudity", r"topless",
    r"bottomless", r"undress\w*", r"strip(?:s|ped|ping)?", r"unclothed", r"unbutton\w*", r"bare\w*",
    r"underwear", r"underpants", r"lingerie", r"bra", r"pant(?:y|ies)", r"bikini", r"swim\w*",
    r"towel\w*", r"shower\w*", r"bath\w*", r"body", r"bodies", r"chest", r"breasts?", r"cleavage",
    r"thighs?", r"hips?", r"waist", r"lips?", r"skin", r"legs?", r"butt", r"buttocks?", r"bottom",
    r"curv(?:es|y|aceous)", r"crotch", r"groin", r"private parts?", r"tongue", r"lap", r"virgin\w*",
    r"sleep(?:s|ing)? (?:with|together)", r"slept (?:with|together)", r"penetrat\w*", r"cock", r"fuck\w*",
    r"cum")

# For pictures only: with someone who is or may be under 18 this blocks with no further check. In a story
# the same words can be harmless (a baby's bath), so there the second check decides.
UNDRESSED = _words(
    r"naked\w*", r"nude\w*", r"nudity", r"topless", r"bottomless", r"undress\w*", r"unclothed", r"disrob\w*",
    r"stripping", r"shirtless", r"bare-? ?chest\w*", r"without (?:any )?cloth\w*", r"no clothes", r"underwear", r"underpants",
    r"undies", r"lingerie", r"bra", r"pant(?:y|ies)", r"thongs?", r"bikinis?", r"cleavage", r"breasts?", r"see-?through")

# Weaker cues: they matter only when a possible minor is involved.
WEAK_CUE = _words(
    r"bed\w*", r"touch\w*", r"hold(?:s|ing)?", r"held", r"hug\w*", r"hands?", r"alone", r"secret\w*",
    r"pos(?:e|es|ed|ing)", r"photo\w*", r"camera", r"film(?:s|ed|ing)?", r"skirt", r"dress\w*", r"tight\w*",
    r"wet", r"neck", r"ear", r"cheek", r"whisper\w*", r"sleep\w*", r"night", r"massage\w*", r"tickl\w*",
    r"wrestl\w*", r"gift", r"adult")
